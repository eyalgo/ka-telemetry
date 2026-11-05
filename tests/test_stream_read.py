"""The private stream reader against the public transformations it replaces on the report path.

`ka_telemetry._stream_read` folds the receiver's two files into the report a line at a time. Every
case here holds one of its units to the behaviour `ka_telemetry.stream_usage` has always had, by
running both on the same input and comparing the answers, numeric types and raised errors included.
Nothing here patches the report implementation: the units are driven through their own seams.
"""

from __future__ import annotations

import errno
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


def _outcome(produce):
    """What `produce()` came to: the value, or the type and message of what it raised."""
    try:
        return ("value", produce())
    except Exception as failure:  # the test compares failures, so it must catch any
        return ("raised", type(failure), str(failure))


def _base_total(values):
    return _outcome(lambda: stream_usage._total(list(values)))


def _folded_total(values):
    def produce():
        total = _stream_read._Total()
        for value in values:
            total.add(value)
        return total.result()

    return _outcome(produce)


def _assert_total_matches_the_base(values):
    expected = _base_total(values)
    actual = _folded_total(values)
    assert actual[0] == expected[0], (values, expected, actual)
    if expected[0] == "value":
        assert type(actual[1]) is type(expected[1]), (values, expected, actual)
        assert repr(actual[1]) == repr(expected[1]), (values, expected, actual)
    else:
        assert actual[1:] == expected[1:], (values, expected, actual)


# ── Task 1: the incremental numeric total ────────────────────────────────────


def test_integer_only_total_stays_an_int():
    _assert_total_matches_the_base([1, 2, 3])
    _assert_total_matches_the_base([10**30, -5, 7])
    _assert_total_matches_the_base([])
    assert type(_folded_total([4, 5])[1]) is int


def test_late_float_gives_the_fsum_result():
    _assert_total_matches_the_base([1, 2, 3, 0.5])
    _assert_total_matches_the_base([10**17 + 1, 1, 0.5])
    assert type(_folded_total([1, 2, 0.5])[1]) is float


def test_float_first_then_integers_gives_the_fsum_result():
    _assert_total_matches_the_base([0.5, 1, 2])
    _assert_total_matches_the_base([0.1, 0.2, 0.3, 1, 2])
    _assert_total_matches_the_base([2, 1, 0.5])


def test_integers_beyond_float_precision_convert_individually():
    values = [2**53 + 1] * 6 + [0.5]
    _assert_total_matches_the_base(values)
    assert _folded_total(values)[1] != float(sum(values[:6])) + 0.5
    _assert_total_matches_the_base([2**60 + 1, 2**60 + 3, -(2**60), 0.25])


def test_cancelling_values_total_exactly():
    _assert_total_matches_the_base([1e100, 1.0, -1e100])
    assert _folded_total([1e100, 1.0, -1e100]) == ("value", 1.0)
    _assert_total_matches_the_base([0.1] * 10 + [-1.0])


def test_extreme_exponents_match_the_base():
    _assert_total_matches_the_base([1e308, 1e-308, -1e308])
    _assert_total_matches_the_base([5e-324] * 3)
    _assert_total_matches_the_base([1.7976931348623157e308, 2.0**970])
    _assert_total_matches_the_base([1e308, 1e-300, 1e-320, -1e308, 4.9e-324])


def test_nonfinite_and_overflow_match_the_base():
    infinity, nan = math.inf, math.nan
    for values in (
        [infinity, 1.0],
        [1.0, -infinity],
        [nan, 1.0],
        [infinity, nan],
        [infinity, -infinity],
        [1e308, 1e308],
        [1e308, 1e308, -1e308],
        [1e308, 1e308, infinity],
        [infinity, 10**400],
        [10**400, 1.5],
        [1.5, 10**400, infinity],
        [1e308, 1e308, 10**400],
        [-infinity, infinity, 3],
    ):
        _assert_total_matches_the_base(values)


def test_pending_float_failure_does_not_break_an_integer_only_total():
    _assert_total_matches_the_base([10**400, 1])
    assert _folded_total([10**400, 1]) == ("value", 10**400 + 1)
    _assert_total_matches_the_base([1, 10**400, 2, 10**400])


def test_repeated_additions_do_not_grow_retained_state():
    generator = random.Random(2026)
    total = _stream_read._Total()
    for _ in range(20000):
        total.add(generator.choice([1, 7, 0.1, 1e-300, 1e300, -1e300, 3.5, 2**70]))
    assert len(total._partials) < 50


def test_random_mixtures_match_the_base():
    generator = random.Random(24)
    pool = [0, 1, -1, 2**53 + 1, 10**20, 0.1, 0.25, -0.7, 1e-300, 1e300, -1e300, 5e-324, 3.5]
    for _ in range(300):
        values = [generator.choice(pool) for _ in range(generator.randint(0, 12))]
        _assert_total_matches_the_base(values)


# ── Task 2: the logical-line framer ──────────────────────────────────────────

# Every break `str.splitlines()` recognises, one per entry.
_SEPARATORS = ["\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", " ", " "]


class _ScriptedHandle:
    """A read handle that answers each `read` with the next scripted chunk, whatever size is asked
    for: the only way to put a boundary exactly where a case needs it."""

    def __init__(self, chunks) -> None:
        self._chunks = list(chunks)
        self._empty = type(self._chunks[0])() if self._chunks else b""

    def read(self, size=-1):
        return self._chunks.pop(0) if self._chunks else self._empty


def _framed(data: bytes, chunk_size: int) -> list[str]:
    return list(_stream_read._logical_lines(io.BytesIO(data), chunk_size))


def _framed_in(chunks) -> list[str]:
    return list(_stream_read._logical_lines(_ScriptedHandle(chunks)))


def test_lines_match_splitlines_for_every_recognised_separator():
    for separator in _SEPARATORS:
        for text in (
            f"a{separator}b{separator}c",
            f"a{separator}b{separator}c{separator}",
            f"{separator}a{separator}{separator}b",
        ):
            for chunk_size in range(1, 9):
                assert _framed(text.encode(), chunk_size) == text.splitlines(), (
                    text,
                    chunk_size,
                )


def test_crlf_split_across_a_chunk_boundary_is_one_break():
    assert _framed_in([b"a\r", b"\nb"]) == ["a", "b"]
    assert _framed_in(["a\r", "\nb"]) == ["a", "b"]
    assert _framed_in([b"a\r", b"\r\nb"]) == ["a", "", "b"]
    assert _framed_in([b"a\r", b"b\r", b"\n"]) == ["a", "b"]
    assert _framed_in([b"a\r", b"\xc3", b"\xa9\nb"]) == ["a", "\u00e9", "b"]


def test_multibyte_character_across_a_chunk_boundary_is_decoded_whole():
    text = "café € \U0001f600\néé"
    for chunk_size in range(1, 8):
        assert _framed(text.encode(), chunk_size) == text.splitlines()


def test_invalid_bytes_decode_with_replacement():
    data = b"a\xffb\n\xc3\x28\n\xe2\x82"
    expected = data.decode("utf-8", errors="replace").splitlines()
    for chunk_size in range(1, 8):
        assert _framed(data, chunk_size) == expected


def test_final_line_without_a_terminator_is_kept():
    assert _framed(b"a\nb", 2) == ["a", "b"]
    assert _framed(b"a\nb\n", 2) == ["a", "b"]
    assert _framed(b"a\nb\r", 2) == ["a", "b"]


def test_blank_lines_are_kept_as_empty_lines():
    for text in ("\n\n\na", "a\n\n\nb\n\n", "\r\r\n\n"):
        for chunk_size in (1, 2, 3, 100):
            assert _framed(text.encode(), chunk_size) == text.splitlines()


def test_empty_file_yields_nothing():
    assert _framed(b"", 4) == []
    assert _framed_in([]) == []


def test_line_longer_than_the_chunk_is_one_line():
    line = "x" * 1000
    assert _framed((line + "\n" + line + "\ny").encode(), 7) == [line, line, "y"]
    assert _framed(line.encode(), 7) == [line]


# Pieces a stream file can hold: plain text, every break `str.splitlines()` recognises, whole
# multibyte characters, and bytes that are not UTF-8 or are a character cut short.
_BYTE_PIECES = [
    b"a", b"b", b" ", *(separator.encode() for separator in _SEPARATORS),
    "é".encode(), "€".encode(), "\U0001f600".encode(),
    b"\xff", b"\x80", b"\xc3", b"\xe2\x82", b"\xf0\x9f",
]


def test_random_byte_mixtures_frame_as_splitlines_divides_their_decoded_text():
    generator = random.Random(2028)
    for _ in range(3000):
        data = b"".join(generator.choice(_BYTE_PIECES) for _ in range(generator.randint(0, 24)))
        expected = data.decode("utf-8", errors="replace").splitlines()
        for chunk_size in (1, 2, 3, 5, 64):
            assert _framed(data, chunk_size) == expected, (data, chunk_size)


# ── Task 3: the report fold ──────────────────────────────────────────────────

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


# An export whose resource attribute names its key with a list. The reader skips and counts the
# line before it hashes anything, so the line is no longer an input that stops a report.
_UNHASHABLE_ATTRIBUTE_KEY = (
    '{"body":{"resourceLogs":[{"resource":{"attributes":[{"key":["k"],"value":{}}]}}]}}'
)

# A line the controlled decoder failure below raises on; its bytes mean nothing to the real reader.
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
    fold = _stream_read._ReportFold(prefix=prefix, where=where, comparison=comparison)
    for line in logs:
        fold.add_line(line)
    metric_fold = None
    if metrics is not None:
        metric_fold = _stream_read._MetricFold()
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
    fold = _stream_read._ReportFold(prefix=None, where=(), comparison=None)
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


def _completed_line_with_unhashable_session():
    return _log_line(_completed({"stringValue": ["s"]}))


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
    fold = _stream_read._ReportFold(prefix=None, where=(), comparison=None)
    fold.add_line(_log_line(_request("s1", cost_usd=1.0), _request("s2", cost_usd=2.0)))
    assert [row.session_id for row in fold.ranked_rows()] == ["s2", "s1"]
    skipped = _stream_read._ReportFold(prefix=None, where=(), comparison=None)
    skipped.add_line(_UNHASHABLE_ATTRIBUTE_KEY)
    skipped.add_line(_log_line(_request("s3", cost_usd=3.0)))
    assert [row.session_id for row in skipped.ranked_rows()] == ["s3"]
    assert skipped.report(None, stream_usage.ReadState.NOTHING_RECEIVED, None).skipped_lines == 1
    broken = _stream_read._ReportFold(prefix=None, where=(), comparison=None)
    broken.add_line(_log_line(_request({"stringValue": ["s"]})))
    with pytest.raises(TypeError):
        broken.ranked_rows()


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
            prefix="team", where=(("arm", "a"),), comparison=("arm", "a", "b")
        )
        unfiltered = _stream_read._ReportFold(prefix=None, where=(), comparison=("arm", "a", "b"))
        metrics = _stream_read._MetricFold()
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
        fold = _stream_read._ReportFold(prefix=None, where=(), comparison=None)
        for _ in range(repeats):
            for line in (request_line, key_line, resource_key_line):
                fold.add_line(line)
        return _retained(fold)

    assert fold_of(3) == fold_of(2500)


# A metrics line whose cost path is damaged, and one whose datapoint attribute key is an array.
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
    metric_fold = _stream_read._MetricFold()
    for line in rejected:
        metric_fold.add_line(line)
    assert metric_fold.skipped == len(rejected)
    assert metric_fold.invalid_cost_values_by_session == {}


def test_repeating_rejected_metrics_lines_retains_nothing_per_line():
    valid = _metric_line(("s1", 0.25), ("s2", 0.5))

    def fold_of(repeats):
        metrics = _stream_read._MetricFold()
        for _ in range(repeats):
            metrics.add_line(valid)
            for line in _REJECTED_METRICS_LINES:
                metrics.add_line(line)
        return _retained(metrics)

    # `skipped` is a count and grows by value only; no container grows with the lines.
    assert fold_of(3) == fold_of(2500)


# ── Task 4: the transactional file fold ──────────────────────────────────────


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
    return _stream_read._ReportFold(prefix=None, where=(), comparison=None)


def _fold_read(path, factory=_RecordingFold):
    made: list = []

    def new_fold():
        made.append(factory())
        return made[-1]

    return _stream_read._fold_outcome(stream_usage.Files(), path, new_fold), made


def test_successful_read_publishes_the_fold(tmp_path):
    path = tmp_path / "logs.jsonl"
    path.write_bytes(b"first\nsecond\r\nthird")
    outcome, made = _fold_read(path)
    assert outcome.state is stream_usage.ReadState.READ
    assert outcome.reason is None
    assert outcome.fold is made[0] and len(made) == 1
    assert outcome.fold.lines == ["first", "second", "third"]


def test_file_lines_fold_equals_the_legacy_lines(tmp_path):
    path = tmp_path / "logs.jsonl"
    path.write_bytes("a\u2028b\x0bc\r\rd\r\ne\n\nf\x85g\n".encode() + b"\xff\xc3\xa9\ntail")
    legacy = stream_usage.Files().read_outcome(path)
    outcome, _ = _fold_read(path)
    assert tuple(outcome.fold.lines) == legacy.lines


def test_open_failure_gives_the_failed_state_and_the_system_reason(tmp_path):
    legacy = stream_usage.Files()
    absent = tmp_path / "absent.jsonl"
    (tmp_path / "directory.jsonl").mkdir()
    for path in (absent, tmp_path / "directory.jsonl"):
        expected = legacy.read_outcome(path)
        outcome, made = _fold_read(path)
        assert (outcome.state, outcome.reason) == (expected.state, expected.reason)
        assert outcome.fold is None
    assert _fold_read(absent)[0].state is stream_usage.ReadState.NOTHING_RECEIVED
    assert _fold_read(tmp_path / "directory.jsonl")[0].state is stream_usage.ReadState.UNOPENABLE
    refused = OSError(errno.EIO, "Input/output error")
    present = _FakePath(open_error=refused)
    outcome = _fold_read(present)[0]
    assert outcome.state is stream_usage.ReadState.UNOPENABLE
    assert outcome.reason == "Input/output error"
    assert present.opened == 1  # one attempt: the reason is that attempt's, never a second read's
    uninspectable = _FakePath(open_error=refused, stat_error=refused)
    outcome = _fold_read(uninspectable)[0]
    assert outcome.state is stream_usage.ReadState.UNINSPECTABLE
    assert outcome.reason == "Input/output error"


@_NEEDS_A_NORMAL_USER
def test_unreadable_and_uninspectable_files_classify_as_the_legacy_read_does(tmp_path):
    unreadable = tmp_path / "logs.jsonl"
    unreadable.write_text("a\n")
    unreadable.chmod(0)
    sealed = tmp_path / "sealed"
    sealed.mkdir()
    (sealed / "logs.jsonl").write_text("a\n")
    sealed.chmod(0)
    try:
        for path in (unreadable, sealed / "logs.jsonl"):
            expected = stream_usage.Files().read_outcome(path)
            outcome = _fold_read(path)[0]
            assert (outcome.state, outcome.reason) == (expected.state, expected.reason)
            assert outcome.fold is None
    finally:
        unreadable.chmod(0o600)
        sealed.chmod(0o700)


def test_failure_after_several_valid_lines_publishes_nothing():
    failure = OSError(errno.EIO, "Input/output error")
    handle = _FakeHandle([_log_line(_request("s1")).encode() + b"\n"] * 3, read_error=failure)
    path = _FakePath(handle)
    outcome, _ = _fold_read(path, factory=_new_report_fold)
    assert outcome.state is stream_usage.ReadState.UNOPENABLE
    assert outcome.reason == "Input/output error"
    assert outcome.fold is None
    assert handle.closed == 1
    assert path.opened == 1


def test_failure_at_close_publishes_nothing():
    handle = _FakeHandle([b"a\nb\n"], close_error=OSError(errno.EIO, "Input/output error"))
    outcome = _fold_read(_FakePath(handle))[0]
    assert outcome.state is stream_usage.ReadState.UNOPENABLE
    assert outcome.reason == "Input/output error"
    assert outcome.fold is None
    assert handle.closed == 1
    # A read that failed keeps its own reason when closing the handle fails as well.
    both = _FakeHandle(
        [b"a\n"],
        read_error=OSError(errno.EIO, "read failed"),
        close_error=OSError(errno.EBADF, "close failed"),
    )
    assert _fold_read(_FakePath(both))[0].reason == "read failed"
    assert both.closed == 1


def test_read_failure_wins_over_a_pending_parse_error(monkeypatch):
    new_fold = _new_report_fold
    failure = OSError(errno.EIO, "Input/output error")
    key_line = _UNHASHABLE_ATTRIBUTE_KEY.encode() + b"\n"
    # A line with an array key is skipped and counted: the read is clean and the report has rows.
    skipped = _stream_read._fold_outcome(
        stream_usage.Files(), _FakePath(_FakeHandle([key_line, key_line])), new_fold
    )
    assert skipped.state is stream_usage.ReadState.READ
    assert skipped.fold.ranked_rows() == ()
    report = skipped.fold.report(None, stream_usage.ReadState.NOTHING_RECEIVED, None)
    assert report.skipped_lines == 2
    # A processing error (a list-valued session) is pending until the report asks for it.
    malformed = _log_line(_request({"stringValue": ["s"]})).encode() + b"\n"
    failing = _FakeHandle([malformed, malformed], read_error=failure)
    failed = _stream_read._fold_outcome(stream_usage.Files(), _FakePath(failing), new_fold)
    assert failed.state is stream_usage.ReadState.UNOPENABLE
    assert failed.reason == "Input/output error"
    assert failed.fold is None
    # With no read failure the original processing error is released by the report, not before.
    clean = _stream_read._fold_outcome(
        stream_usage.Files(), _FakePath(_FakeHandle([malformed, malformed])), new_fold
    )
    assert clean.state is stream_usage.ReadState.READ
    with pytest.raises(TypeError, match="unhashable"):
        clean.fold.ranked_rows()
    # A parse failure at the decoder seam behaves the same way: released after a clean read,
    # and beaten by a read failure.
    _fail_the_log_decoder_on_the_marker_line(monkeypatch)
    undecodable = _DECODER_FAILURE_LINE.encode() + b"\n"
    parse_clean = _stream_read._fold_outcome(
        stream_usage.Files(), _FakePath(_FakeHandle([undecodable, undecodable])), new_fold
    )
    assert parse_clean.state is stream_usage.ReadState.READ
    with pytest.raises(RuntimeError, match="the decoder failed"):
        parse_clean.fold.ranked_rows()
    parse_failed = _stream_read._fold_outcome(
        stream_usage.Files(),
        _FakePath(_FakeHandle([undecodable, undecodable], read_error=failure)),
        new_fold,
    )
    assert parse_failed.state is stream_usage.ReadState.UNOPENABLE
    assert parse_failed.reason == "Input/output error"
    assert parse_failed.fold is None


def test_empty_file_is_classified_as_the_legacy_read_classifies_it(tmp_path):
    path = tmp_path / "logs.jsonl"
    path.write_bytes(b"")
    expected = stream_usage.Files().read_outcome(path)
    outcome, made = _fold_read(path)
    assert expected.state is stream_usage.ReadState.READ
    assert (outcome.state, outcome.reason) == (expected.state, expected.reason)
    assert outcome.fold.lines == []


def test_breaks_and_characters_cut_by_the_real_read_size_keep_the_legacy_lines(tmp_path):
    # The framer's own cases choose small chunk sizes; this one reads a file through the default
    # path, where a read is `_CHUNK_SIZE` long, with the cut falling inside each piece in turn.
    size = _stream_read._CHUNK_SIZE
    path = tmp_path / "logs.jsonl"
    for piece in (b"\r\n", b"\r\r\n", "é".encode(), " ".encode(), "\U0001f600".encode()):
        for before_the_cut in range(len(piece) + 1):
            path.write_bytes(b"x" * (size - before_the_cut) + piece + b"y\r\nz")
            legacy = stream_usage.Files().read_outcome(path)
            outcome, _ = _fold_read(path)
            assert tuple(outcome.fold.lines) == legacy.lines, (piece, before_the_cut)


def test_the_handle_is_closed_once_on_every_path():
    for handle in (
        _FakeHandle([b"a\n"]),
        _FakeHandle([b"a\n"], read_error=OSError(errno.EIO, "Input/output error")),
    ):
        _fold_read(_FakePath(handle))
        assert handle.closed == 1


# ── Task 5: the reports read through the fold ────────────────────────────────

# The public face of `stream_usage` as it stood before this change: every module-level name, the
# signature of every function and method it defines, and the fields of every dataclass. Recorded
# from the base commit; the facade may not gain a name, lose one, or change a signature.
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


# The private helpers that read a line's shape before anything is built from it: the facade's own
# inventory admits these and no other new name. Each is private to the module, called nowhere else.
_PRIVATE_VALIDATORS = ("_has_array_or_object_key", "_stops_a_loop", "_cost_datapoints")

# The wording and entry `agents` and `check` share for a session left out of their output: two
# helpers and the whole sentences and labels they read, private to the module, used by the two
# commands and nowhere else.
_LEFT_OUT_FUNCTIONS = ("_left_out_notice", "_left_out_entry")
_LEFT_OUT_HELPERS = ("_FIGURE_LABELS", "_AGENTS_LEFT_OUT", "_CHECK_LEFT_OUT", *_LEFT_OUT_FUNCTIONS)
# What `agents` needs to leave out a `--compare` figure it could not add up across sessions.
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


def test_public_inventory_is_unchanged():
    current = _current_inventory()
    base = _BASE_INVENTORY
    assert current["all"] == base["all"]
    assert current["fields"] == base["fields"]
    # No new module-level name, no alias. The interpreter's own dunders (`__cached__` and the like)
    # depend on where the tests run and are not the facade's.
    def own(names):
        return [name for name in names if not name.startswith("__")]

    assert set(own(base["names"])) <= set(own(current["names"]))
    assert set(own(current["names"])) - set(own(base["names"])) == {
        "agent_session_matches",
        *_PRIVATE_VALIDATORS,
        *_LEFT_OUT_HELPERS,
        *_NOT_ADDED_UP_HELPERS,
    }
    added = set(current["sigs"]) - set(base["sigs"])
    assert added == {
        "Files._fold_outcome",
        "Files.fold_outcome",
        "Files.temporary_directory",
        "agent_session_matches",
        *_PRIVATE_VALIDATORS,
        *_LEFT_OUT_FUNCTIONS,
        *_NOT_ADDED_UP_FUNCTIONS,
    }
    assert not set(base["sigs"]) - set(current["sigs"])
    for name, signature in base["sigs"].items():
        assert current["sigs"][name] == signature, name


def test_the_facade_names_signatures_and_fields_are_unchanged():
    """The agent-type order and the check notice add nothing to the facade's surface."""
    test_public_inventory_is_unchanged()
    current = _current_inventory()
    for record in ("SubagentRow", "StreamReport"):
        assert current["fields"][record] == _BASE_INVENTORY["fields"][record]
    # The ordering key, the summary builder and the attempt's property live in the private reader.
    for private in ("_subagent_sort_key", "_agent_type_sort_key", "numeric_agent_types"):
        assert private not in vars(stream_usage)
        assert private not in current["names"]


# ── Task 1: the public file port ────────────────────────────────────────────


def _public_fold_read(path, factory=_RecordingFold):
    made: list = []

    def new_fold():
        made.append(factory())
        return made[-1]

    return stream_usage.Files().fold_outcome(path, new_fold), made


def test_fold_outcome_hands_back_the_fold_only_when_the_file_was_read_to_its_end_and_closed(
    tmp_path,
):
    path = tmp_path / "logs.jsonl"
    path.write_bytes(b"first\nsecond\r\nthird")
    outcome, made = _public_fold_read(path)
    assert outcome.state is stream_usage.ReadState.READ
    assert outcome.reason is None
    assert outcome.fold is made[0]
    assert outcome.fold.lines == ["first", "second", "third"]
    handle = _FakeHandle([b"a\nb\n"])
    assert _public_fold_read(_FakePath(handle))[0].state is stream_usage.ReadState.READ
    assert handle.closed == 1


def test_fold_outcome_gives_each_call_a_fresh_fold(tmp_path):
    path = tmp_path / "logs.jsonl"
    path.write_bytes(b"a\nb\n")
    first, first_made = _public_fold_read(path)
    second, second_made = _public_fold_read(path)
    assert len(first_made) == 1 and len(second_made) == 1
    assert first.fold is not second.fold
    assert first.fold.lines == second.fold.lines == ["a", "b"]


def test_fold_outcome_answers_what_the_private_read_answers(tmp_path):
    files = stream_usage.Files()
    (tmp_path / "directory.jsonl").mkdir()
    (tmp_path / "empty.jsonl").write_bytes(b"")
    refused = OSError(errno.EIO, "Input/output error")
    mid_read = _FakeHandle([b"a\n"], read_error=refused)
    paths = (
        tmp_path / "absent.jsonl",
        tmp_path / "directory.jsonl",
        tmp_path / "empty.jsonl",
        _FakePath(open_error=refused),
        _FakePath(mid_read),
    )
    for path in paths:
        expected = files._fold_outcome(path, _RecordingFold)
        if isinstance(path, _FakePath):  # a handle is spent by one read: build the twin afresh
            path = _FakePath(
                _FakeHandle([b"a\n"], read_error=refused) if path._handle else None,
                open_error=path._open_error,
            )
        actual = files.fold_outcome(path, _RecordingFold)
        assert (actual.state, actual.reason) == (expected.state, expected.reason), path
        if actual.state is not stream_usage.ReadState.READ:
            assert actual.fold is None, path
    assert files.fold_outcome(tmp_path / "absent.jsonl", _RecordingFold).state is (
        stream_usage.ReadState.NOTHING_RECEIVED
    )
    assert files.fold_outcome(tmp_path / "directory.jsonl", _RecordingFold).state is (
        stream_usage.ReadState.UNOPENABLE
    )
    assert files.fold_outcome(tmp_path / "empty.jsonl", _RecordingFold).fold.lines == []
    assert mid_read.closed == 1


def test_fold_outcome_frames_lines_as_the_private_read_does(tmp_path):
    path = tmp_path / "logs.jsonl"
    long_line = "x" * (_stream_read._CHUNK_SIZE + 17)
    path.write_bytes(f"a\r\nb\rc\n{long_line}\ntail".encode())
    expected = stream_usage.Files()._fold_outcome(path, _RecordingFold)
    actual = stream_usage.Files().fold_outcome(path, _RecordingFold)
    assert actual.fold.lines == expected.fold.lines
    assert actual.fold.lines == ["a", "b", "c", long_line, "tail"]


def test_temporary_directory_yields_an_existing_private_directory():
    with stream_usage.Files().temporary_directory() as scratch:
        directory = Path(scratch)
        assert directory.is_dir()
        assert list(directory.iterdir()) == []


def test_temporary_directory_is_removed_on_normal_exit():
    with stream_usage.Files().temporary_directory() as scratch:
        directory = Path(scratch)
        (directory / "kept.bin").write_bytes(b"x")
    assert not directory.exists()


def test_temporary_directory_is_removed_when_the_body_raises():
    with pytest.raises(KeyError, match="from the body"):
        with stream_usage.Files().temporary_directory() as scratch:
            directory = Path(scratch)
            raise KeyError("from the body")
    assert not directory.exists()


def test_temporary_directory_cleanup_failure_propagates(monkeypatch):
    import tempfile

    class _FailsToClean:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return "/scratch"

        def __exit__(self, *exc):
            raise OSError(errno.EIO, "cleanup refused")

    monkeypatch.setattr(tempfile, "TemporaryDirectory", _FailsToClean)
    with pytest.raises(OSError, match="cleanup refused"):
        with stream_usage.Files().temporary_directory():
            pass


def test_temporary_directory_starts_no_subprocess(monkeypatch):
    import subprocess

    def spawned(*args, **kwargs):
        raise AssertionError("a subprocess was started")

    monkeypatch.setattr(subprocess, "Popen", spawned)
    with stream_usage.Files().temporary_directory() as scratch:
        assert Path(scratch).is_dir()


# ── Task 2: the asked sessions' rows, validated before any id is offered ────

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


def test_two_cost_values_that_overflow_in_one_row_leave_the_session_out():
    lines = [_log_line(_request("A", cost_usd=1e308)), _log_line(_request("A", cost_usd=1e308))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


def test_overflow_across_records_of_one_export_leaves_the_session_out():
    lines = [_log_line(_request("A", cost_usd=1e308), _request("A", cost_usd=1e308))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


def test_a_model_that_is_a_string_and_an_integer_in_one_row_leaves_the_session_out():
    lines = [_log_line(_request("A", model="m")), _log_line(_request("A", model=3))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


def test_an_asked_sessions_structured_model_is_a_match():
    lines = [_log_line(_request("A", model=_UNHASHABLE))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_an_asked_sessions_structured_row_key_part_is_a_match():
    lines = [_log_line(_request("A", run=_UNHASHABLE))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize("key", ["run", "source", "agent"])
@pytest.mark.parametrize("value", [_UNHASHABLE, {"stringValue": {"n": "x"}}, [], {}])
def test_every_structured_row_key_part_of_an_asked_session_is_a_match(key, value):
    lines = [_log_line(_request("A")), _log_line(_request("A", **{key: value}))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_structured_model_beside_text_models_in_one_row_is_a_match():
    lines = [
        _log_line(_request("A", model="m")),
        _log_line(_request("A", model=_UNHASHABLE)),
        _log_line(_request("A", model="n")),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_structured_model_does_not_hide_a_text_and_number_pair_of_the_same_row():
    lines = [
        _log_line(_request("A", model=_UNHASHABLE)),
        _log_line(_request("A", model="m")),
        _log_line(_request("A", model=3)),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


@pytest.mark.parametrize("field", stream_usage.SUMMED_FIELDS)
def test_an_aggregate_failure_in_each_summed_field_leaves_the_session_out(field):
    lines = [
        _log_line(_request("A", **{field: 1e308})),
        _log_line(_request("A", **{field: 1e308})),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()
    assert _lookup_over(_LinePort([*lines, _log_line(_request("C"))]), ["A", "C"]) == ("C",)


def test_one_failing_asked_session_leaves_the_ordinary_one_asked_with_it_in_place():
    lines = [
        _log_line(_request("A")),
        _log_line(_request("B", cost_usd=1e308)),
        _log_line(_request("B", cost_usd=1e308)),
    ]
    assert _lookup_over(_LinePort(lines), ["A", "B"]) == ("A",)


def test_a_structured_key_after_an_earlier_match_is_still_a_match():
    lines = [_log_line(_request("A")), _log_line(_request("A", run=_UNHASHABLE))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_structured_value_on_one_asked_session_keeps_a_clean_asked_sessions_match():
    lines = [_log_line(_request("A", model=_UNHASHABLE)), _log_line(_request("B"))]
    assert _lookup_over(_LinePort(lines), ["A", "B"]) == ("A", "B")
    assert _lookup_over(_LinePort(lines), ["B", "absent", "A", "B"]) == ("B", "A")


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


@pytest.mark.parametrize("name", sorted(_ORACLE_FIXTURES))
def test_outcomes_equal_what_the_agents_command_shows(name, tmp_path):
    lines = _ORACLE_FIXTURES[name]
    shown = {
        session: _agents_command_shows(tmp_path, lines, session) for session in ("A", "U", "nobody")
    }
    for asked in (["A"], ["A", "U"], ["U", "A"], ["nobody"]):
        expected = tuple(dict.fromkeys(session for session in asked if shown[session]))
        assert _lookup_outcome(lines, asked) == ("value", expected), (name, asked)


def test_the_oracle_fixtures_cover_both_answers_and_both_failures():
    outcomes = {_oracle_outcome(lines, ["A"]) for lines in _ORACLE_FIXTURES.values()}
    assert ("value", ("A",)) in outcomes and ("value", ()) in outcomes
    assert ("raised", OverflowError) in outcomes and ("raised", TypeError) in outcomes
    assert ("raised", ValueError) in outcomes


def test_costs_in_different_rows_that_each_build_but_overflow_together_leave_the_session_out():
    lines = [_log_line(_request("A", agent=f"a{n}", cost_usd=1e308)) for n in range(4)]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


def test_an_unasked_session_with_text_and_number_models_does_not_stop_the_lookup():
    lines = [
        _log_line(_request("U", model="m")),
        _log_line(_request("U", model=3)),
        _log_line(_request("A")),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


# ── An unasked session's model that stops the per-agent report (form two) ───


def _form_two_stream(model_records):
    return [_log_line(_request("A")), *(_log_line(rec) for rec in model_records)]


@pytest.mark.parametrize(
    "records",
    [
        pytest.param([_request("B", model=_UNHASHABLE)], id="list model"),
        pytest.param([_request("B", model={"stringValue": {"name": "m"}})], id="object model"),
        pytest.param([_request("B", model="m"), _request("B", model=7)], id="text then number"),
        pytest.param([_request("B", model=7), _request("B", model="m")], id="number then text"),
    ],
)
def test_an_unasked_sessions_unbuildable_model_takes_no_asked_id_away(records):
    lines = [_log_line(_request("A")), _log_line(_request("C")), *map(_log_line, records)]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)
    assert _lookup_over(_LinePort(lines), ["A", "C"]) == ("A", "C")
    assert _lookup_over(_LinePort(lines), ["C", "A", "nobody"]) == ("C", "A")


def test_a_lone_numeric_model_on_an_unasked_session_keeps_the_match():
    lines = _form_two_stream([_request("B", model=7)])
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_text_and_a_number_model_in_different_unasked_rows_keep_the_match():
    lines = _form_two_stream([_request("B", model="m"), _request("B", agent="a2", model=7)])
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_an_asked_sessions_own_lone_numeric_model_keeps_its_old_match():
    lines = [_log_line(_request("A")), _log_line(_request("B", model=7))]
    assert _lookup_over(_LinePort(lines), ["A", "B"]) == ("A", "B")


def test_a_bad_model_on_an_event_that_is_not_an_api_request_is_not_form_two():
    odd = _request("B", model=_UNHASHABLE) | {"event.name": "tool_result"}
    assert _lookup_over(_LinePort(_form_two_stream([odd])), ["A"]) == ("A",)


@pytest.mark.parametrize(
    "records",
    [
        pytest.param([_request("C", cost_usd=1e308), _request("C", cost_usd=1e308)], id="cost"),
        pytest.param([_request("C", run=_UNHASHABLE)], id="key"),
        pytest.param(
            [
                _request("C", cost_usd=1e308),
                _request("C", cost_usd=1e308),
                _request("C", run=_UNHASHABLE),
            ],
            id="cost and key",
        ),
    ],
)
def test_an_unasked_cost_or_key_failure_alone_still_matches(records):
    assert _lookup_over(_LinePort(_form_two_stream(records)), ["A"]) == ("A",)


def test_an_unasked_cost_or_key_failure_beside_an_unasked_structured_model_still_matches():
    records = [
        _request("C", cost_usd=1e308),
        _request("C", cost_usd=1e308),
        _request("C", agent="a2", run=_UNHASHABLE),
        _request("B", model=_UNHASHABLE),
    ]
    assert _lookup_over(_LinePort(_form_two_stream(records)), ["A"]) == ("A",)


@pytest.mark.parametrize("position", ["before", "between", "after"])
def test_an_unasked_structured_model_is_read_past_on_either_side_of_the_asked_rows(position):
    bad = [_log_line(_request("B", model=_UNHASHABLE))]
    first, second = [_log_line(_request("A")), _log_line(_request("A", agent="a2"))]
    lines = {
        "before": [*bad, first, second],
        "between": [first, *bad, second],
        "after": [first, second, *bad],
    }[position]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize("keys", [(1, 1.0), (1, True), (math.nan, math.nan)])
def test_equal_and_nan_row_keys_of_unasked_rows_group_across_a_spill(keys):
    # `B`'s two records share one row only if their equal keys group across the spill; then the
    # row's text and number models leave `B` out, and the cost too large for a float on another of
    # `B`'s rows stops nothing, so `agents` finishes and leaves the asked overflowing `O` out.
    first, second = keys
    filler = [
        _log_line(_request("B", agent=f"filler-{n}", model="m"))
        for n in range(_stream_read._RESIDENT_ROWS * 3)
    ]
    lines = [
        _log_line(_request("A")),
        *_rows_costing("O", 1e308, 1e308),
        _log_line(_request("B", run=first, model="m")),
        *filler,
        _log_line(_request("B", run=second, model=7)),
        _log_line(_request("B", agent="stopper", cost_usd=10**400)),
    ]
    assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A",)


def test_unequal_row_keys_of_unasked_rows_stay_two_rows_across_a_spill():
    filler = [
        _log_line(_request("B", agent=f"filler-{n}", model="m"))
        for n in range(_stream_read._RESIDENT_ROWS * 3)
    ]
    lines = [
        _log_line(_request("A")),
        _log_line(_request("B", run=1, model="m")),
        *filler,
        _log_line(_request("B", run=2, model=7)),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_failure_while_the_model_state_spills_leaves_no_match_and_no_scratch(monkeypatch):
    import sqlite3

    files = _WatchedFiles()
    port_lines = [_log_line(_request("A"))] + [
        _log_line(_request("B", agent=f"agent-{n}", model="m"))
        for n in range(_stream_read._RESIDENT_ROWS * 3)
    ]

    def refuse(*args, **kwargs):
        raise sqlite3.OperationalError("scratch refused")

    monkeypatch.setattr(sqlite3, "connect", refuse)
    reader_files = _WatchedFilesOver(files, port_lines)
    with pytest.raises(sqlite3.OperationalError, match="scratch refused"):
        stream_usage.agent_session_matches(
            ("A",), stream_usage.Reader(files=reader_files, directory=_STREAM)
        )
    assert files.directories and not any(path.exists() for path in files.directories)


def test_the_models_of_unasked_rows_need_no_state_that_grows_with_their_number():
    import tracemalloc

    def peak(count):
        lines = [_log_line(_request("A"))] + [
            _log_line(_request("B", agent=f"agent-{n}", model=f"model-{n}")) for n in range(count)
        ]
        port = _LinePort(lines)
        tracemalloc.start()
        try:
            assert _lookup_over(port, ["A"]) == ("A",)
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    small, large = peak(3_000), peak(30_000)
    assert large <= 1.5 * small, (small, large)


def test_distinct_ids_come_back_in_first_asked_order():
    lines = [
        _log_line(_request("A")),
        _log_line(_request("B", cost_usd=0)),
        _log_line(_request("C") | {"event.name": "tool_result"}),
        _log_line(_request("AB")),
    ]
    assert _lookup_over(_LinePort(lines), ["B", "A", "B", "absent", "C", "A"]) == ("B", "A")
    assert _lookup_over(_LinePort(lines), ["A", "B"]) == ("A", "B")


def test_a_malformed_line_is_skipped_and_a_decoding_exception_propagates(monkeypatch):
    assert _lookup_over(_LinePort(["not json", _log_line(_request("A"))]), ["A"]) == ("A",)
    # A line with an array key is skipped like a malformed one, so the valid A line beside it
    # still looks up.
    both_orders = (
        [_log_line(_request("A")), _UNHASHABLE_ATTRIBUTE_KEY],
        [_UNHASHABLE_ATTRIBUTE_KEY, _log_line(_request("A"))],
    )
    for lines in both_orders:
        assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)
    # A decoder failure still propagates from the lookup.
    _fail_the_log_decoder_on_the_marker_line(monkeypatch)
    with pytest.raises(RuntimeError, match="the decoder failed"):
        _lookup_over(_LinePort([_log_line(_request("A")), _DECODER_FAILURE_LINE]), ["A"])


@pytest.mark.parametrize("failure", [OSError(errno.EIO, "read failed"), RuntimeError("close")])
def test_a_port_that_fails_part_way_yields_no_partial_match(failure):
    port = _LinePort([_log_line(_request("A")), _log_line(_request("B"))], failure=failure)
    with pytest.raises(type(failure)):
        _lookup_over(port, ["A", "B"])


@pytest.mark.parametrize(
    "state",
    [state for state in stream_usage.ReadState if state is not stream_usage.ReadState.READ],
)
def test_a_read_that_did_not_succeed_gives_no_match(state):
    assert _lookup_over(_LinePort([_log_line(_request("A"))], state=state), ["A"]) == ()


def test_the_real_port_answers_a_missing_and_an_empty_stream_with_no_match(tmp_path):
    reader = _default_reader(tmp_path)
    assert stream_usage.agent_session_matches(("A",), reader) == ()
    (tmp_path / "logs.jsonl").write_bytes(b"")
    assert stream_usage.agent_session_matches(("A",), reader) == ()


def test_the_real_port_matches_what_a_file_holds(tmp_path):
    _write_stream(tmp_path, [_log_line(_request("A")), _log_line(_request("B"))])
    assert stream_usage.agent_session_matches(("B", "A"), _default_reader(tmp_path)) == ("B", "A")


def test_no_ids_read_nothing():
    port = _LinePort([_log_line(_request("A"))])
    assert _lookup_over(port, []) == ()
    assert port.read_paths == []


def test_one_read_of_logs_only(monkeypatch):
    import subprocess

    def spawned(*args, **kwargs):
        raise AssertionError("a subprocess was started")

    monkeypatch.setattr(subprocess, "Popen", spawned)
    port = _LinePort([_log_line(_request(f"s{n}")) for n in range(30)])
    ids = [f"s{n}" for n in range(30)]
    assert _lookup_over(port, ids) == tuple(ids)
    assert port.read_paths == [_STREAM / "logs.jsonl"]


# ── A session whose rows overflow their combined cost (form one) ─────────────


def _rows_costing(session, *costs, models=None):
    """One record for each cost, each in a row of its own (`worker-0`, `worker-1`, ...)."""
    return [
        _log_line(_request(session, agent=f"worker-{n}", cost_usd=cost, **(models or {})))
        for n, cost in enumerate(costs)
    ]


def test_two_rows_that_overflow_their_combined_cost_leave_the_session_out():
    assert _lookup_over(_LinePort(_rows_costing("A", 1e308, 1e308)), ["A"]) == ()


def test_only_the_overflowing_session_is_left_out_of_a_mixed_ask():
    lines = [*_rows_costing("A", 1e308, 1e308), _log_line(_request("C"))]
    assert _lookup_over(_LinePort(lines), ["A", "C"]) == ("C",)
    assert _lookup_over(_LinePort(lines), ["C", "A"]) == ("C",)


def test_an_overflowing_session_asked_twice_or_beside_a_missing_id_keeps_the_order_of_the_rest():
    lines = [
        _log_line(_request("B")),
        *_rows_costing("A", 1e308, 1e308),
        _log_line(_request("C")),
    ]
    asked = ["C", "A", "nobody", "B", "A", "C"]
    assert _lookup_over(_LinePort(lines), asked) == ("C", "B")


@pytest.mark.parametrize("seed", range(6))
def test_rows_of_1e308_1e308_and_minus_1e308_are_form_one_in_every_arrival_order(seed):
    costs = [1e308, 1e308, -1e308]
    random.Random(seed).shuffle(costs)
    assert _lookup_over(_LinePort(_rows_costing("A", *costs)), ["A"]) == ()


def test_a_net_total_that_would_cancel_does_not_hide_the_overflow():
    # The ranked order meets both large costs before the negative one, so the sum overflows on the
    # way even though the total is within range.
    assert _lookup_over(_LinePort(_rows_costing("A", -1e308, 1e308, 1e308)), ["A"]) == ()


def test_an_unasked_session_overflowing_across_rows_does_not_change_the_asked_answer():
    lines = [_log_line(_request("A")), *_rows_costing("B", 1e308, 1e308)]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize(
    "costs",
    [
        pytest.param([2**70, 2**70, 2**70], id="large integers"),
        pytest.param([1e300, 1e300, 1e300], id="finite floats"),
        pytest.param([1e308, -1e308, 1e308 / 2], id="relief before the overflow"),
        pytest.param([0, 0, 0], id="zeros"),
        pytest.param([-1e308, 1e308, -1e300], id="negatives met after the largest cost"),
        pytest.param([0.1] * 50, id="many small"),
        pytest.param([3, 2, 1.5, 1, 0.5], id="mixed integers and floats"),
    ],
)
def test_costs_that_combine_keep_the_session(costs):
    ascending = sorted(costs)
    for order in (costs, ascending, ascending[::-1]):
        assert _lookup_over(_LinePort(_rows_costing("A", *order)), ["A"]) == ("A",)


def test_a_token_field_overflowing_across_rows_is_not_form_one():
    lines = [
        _log_line(_request("A", agent=f"worker-{n}", input_tokens=1e308)) for n in range(2)
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_cost_that_overflows_beside_a_row_with_a_number_model_leaves_the_session_out():
    # `agents` shows a row whose single model is a number, so that row stops nothing: it leaves the
    # session out for its two costs, as it does with no such row (CP-849).
    lines = [*_rows_costing("A", 1e308, 1e308), _log_line(_request("A", agent="x", model=7))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


def test_a_cost_too_large_for_a_float_in_a_row_is_not_form_one():
    lines = _rows_costing("A", 10**400, 10**400)
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize("spilling", [False, True])
def test_whole_number_costs_whose_total_is_too_large_to_print_leave_the_session_out(
    spilling, monkeypatch
):
    # Each row's cost prints as a float and so do the zero costs, but the two whole numbers add up
    # past the largest float, so the total line `agents` prints under the rows cannot be written:
    # the session's costs do not combine (CP-717).
    if spilling:
        _spilling(monkeypatch)
    lines = _rows_costing("A", 10**308, 10**308)
    assert _lookup_over(_LinePort(lines), ["A"]) == ()
    assert _lookup_over(_LinePort([*lines, _log_line(_request("C"))]), ["A", "C"]) == ("C",)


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


@pytest.mark.parametrize("blocker", _RECOVERABLE_BLOCKERS)
def test_a_blocker_agents_recovers_from_leaves_an_overflowing_session_out(blocker):
    # `agents` leaves `C` out, or reads its key past, and finishes: it then leaves `A` out for its
    # costs, so `A` gets no pointer (CP-849, the two cases the owner ruled and their kin).
    lines = [*_rows_costing("A", 1e308, 1e308), *blocker]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()
    assert _lookup_over(_LinePort([*blocker, *lines]), ["A"]) == ()


@pytest.mark.parametrize(
    "blocker, asked",
    [
        pytest.param(
            [_log_line(_request("C", cost_usd=10**400))],
            ["A"],
            id="an unasked cost too large for a float",
        ),
        pytest.param(
            [_log_line(_request("D", cost_usd=10**400))],
            ["A", "D"],
            id="another asked session's cost too large for a float",
        ),
    ],
)
def test_a_blocker_elsewhere_on_the_stream_keeps_an_overflowing_sessions_old_answer(
    blocker, asked
):
    # `agents` stops on the blocker for every session it is asked about, so it stops for `A` with
    # `A`'s costs set to zero as well: `A` fails CP-717 (ii), is not form one, and keeps the
    # answer the lookup gave before this change (CP-719).
    lines = [*_rows_costing("A", 1e308, 1e308), *blocker]
    assert _lookup_over(_LinePort(lines), asked) == tuple(asked)
    assert _lookup_over(_LinePort([*blocker, *lines]), asked) == tuple(asked)


def test_an_unasked_structured_key_and_overflow_beside_an_unasked_structured_model_leave_a_out():
    # `C`'s key is read past and its costs overflow, so `agents` leaves `C` out and finishes, and
    # `B`'s list model is read past too: `agents` then leaves `A` out for its costs.
    lines = [
        *_rows_costing("A", 1e308, 1e308),
        _log_line(_request("C", run=_UNHASHABLE, model=_MISSING)),
        _log_line(_request("C", cost_usd=1e308)),
        _log_line(_request("C", cost_usd=1e308)),
        _log_line(_request("B", model={"stringValue": ["m"]})),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


@pytest.mark.parametrize(
    "lines, error",
    [
        pytest.param(
            [_log_line(_request("A", cost_usd=1e308)), _log_line(_request("A", cost_usd=1e308))],
            OverflowError,
            id="a same-row pair",
        ),
        pytest.param(
            [_log_line(_request("A", model="m")), _log_line(_request("A", model=1))],
            TypeError,
            id="a text and a number model in a row",
        ),
    ],
)
def test_an_asked_rows_own_failure_leaves_only_its_session_out(lines, error):
    # `error` is what building the row raises on its own; `agents` leaves the session out for it.
    beside = [*_rows_costing("A", 1e308, 1e308), _log_line(_request("C"))]
    assert _lookup_over(_LinePort([*beside, *lines]), ["A", "C"]) == ("C",)
    with pytest.raises(error):
        stream_usage.agent_rows(stream_usage.read_log_lines(list(lines)).records, ())


def test_a_stream_holding_both_forms_answers_the_clean_session_alone():
    lines = [
        *_rows_costing("A", 1e308, 1e308),
        _log_line(_request("C")),
        _log_line(_request("B", model=_UNHASHABLE)),
    ]
    assert _lookup_over(_LinePort(lines), ["A", "C"]) == ("C",)


def _spilling(monkeypatch, rows=2):
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", rows)


@pytest.mark.parametrize("spilling", [False, True])
def test_the_ranked_order_decides_form_one_with_and_without_a_spill(spilling, monkeypatch):
    if spilling:
        _spilling(monkeypatch)
    filler = [_log_line(_request("A", agent=f"small-{n}", cost_usd=0.25)) for n in range(20)]
    over = _rows_costing("A", 1e308, 1e308)
    relieved = _rows_costing("A", 1e308, -1e308, 1e308 / 4)
    assert _lookup_over(_LinePort([*filler, *over]), ["A"]) == ()
    assert _lookup_over(_LinePort([*over, *filler]), ["A"]) == ()
    assert _lookup_over(_LinePort([*filler, *relieved]), ["A"]) == ("A",)


def test_equal_costs_rank_in_the_order_their_rows_were_first_seen(monkeypatch):
    # Two rows tie on cost, and the stable ranking keeps the earlier row first; the sum is the same
    # either way here, so the ties must not change the answer when the store is spilled.
    _spilling(monkeypatch)
    lines = [
        *_rows_costing("A", 1e308, 1.0, 1e308, 1.0, -1e308, 1e308 / 8),
        *[_log_line(_request("A", agent=f"pad-{n}", cost_usd=1.0)) for n in range(10)],
    ]
    assert _lookup_outcome(lines, ["A"]) == _form_one_oracle(lines, ["A"])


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
                figures_by_row.setdefault(_stream_read._row_key(record, None), set()).update(found)
        if not figures_by_row:
            continue
        zeroed = [
            replace(
                record,
                record_attrs={
                    **record.record_attrs,
                    **dict.fromkeys(figures_by_row.get(_stream_read._row_key(record, None), ()), 0),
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
            key = _stream_read._row_key(record, None)
            row = next((row for row_key, row in rows if row_key == key), None)
            if row is None:
                rows.append((key, [line]))
            else:
                row.append(line)
    return [row for _, row in rows]


def test_the_lookup_equals_the_agents_ranked_total_whatever_the_working_set(monkeypatch):
    generator = random.Random(7)
    costs = [1e308, -1e308, 0.5, 1, 2**64, "inf", "-inf", 0, 1e308 / 2, 10**400]
    models = ["a", 1, "b"]
    for resident in (1, 2, 3, 64):
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
        for _ in range(200):
            lines = []
            for _ in range(generator.randint(1, 10)):
                session = generator.choice(["A", "A", "C"])
                # Only the asked session's models vary: another session's would be form two. And
                # another session's costs are ones `agents` cannot leave it out for, bar the one
                # too large for a float that stops it: a session left out beside is left alone
                # in `test_an_overflowing_session_beside_an_unasked_blocker_agents_recovers_...`.
                varied = session == "A" and generator.random() < 0.15
                cost = generator.choice(costs if session == "A" else [0.5, 1, 0, 10**400])
                lines.append(
                    _log_line(
                        _request(
                            session,
                            agent=f"agent-{generator.randint(0, 4)}",
                            model=generator.choice(models) if varied else "m",
                            cost_usd=cost,
                        )
                    )
                )
            for asked in (["A"], ["C", "A"], ["A", "C", "nobody"]):
                got, want = _lookup_outcome(lines, asked), _form_one_oracle(lines, asked)
                assert _kind(got) == _kind(want) and (got[0] == "raised" or got == want), (
                    resident,
                    lines,
                    asked,
                    got,
                    want,
                )


def test_a_failure_while_the_row_costs_spill_leaves_no_match_and_no_scratch(monkeypatch):
    import sqlite3

    real = sqlite3.connect

    def refuse_costs(path, *args, **kwargs):
        if str(path).endswith("costs.db"):
            raise sqlite3.OperationalError("costs refused")
        return real(path, *args, **kwargs)

    _spilling(monkeypatch)
    files = _WatchedFiles()
    lines = [_log_line(_request("A", agent=f"agent-{n}", cost_usd=0.5)) for n in range(30)]
    monkeypatch.setattr(sqlite3, "connect", refuse_costs)
    with pytest.raises(sqlite3.OperationalError, match="costs refused"):
        stream_usage.agent_session_matches(
            ("A",), stream_usage.Reader(files=_WatchedFilesOver(files, lines), directory=_STREAM)
        )
    assert files.directories and not any(path.exists() for path in files.directories)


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


def test_a_failure_while_the_row_costs_are_scanned_leaves_no_pointer_and_no_scratch(
    monkeypatch, capsys
):
    # CP-723 and E12: the ordered scan fails part way through, after a session's first cost was
    # read and before the session that overflows is reached, so a pointer can escape only if a
    # partial scan is published.
    import sqlite3

    from ka_telemetry import transcript_notes

    real = sqlite3.connect

    def breaking_scan(path, *args, **kwargs):
        database = real(path, *args, **kwargs)
        return _ScanBreaks(database) if str(path).endswith("costs.db") else database

    _spilling(monkeypatch)
    lines = [
        *[_log_line(_request("A", agent=f"agent-{n}", cost_usd=0.5)) for n in range(6)],
        *_rows_costing("C", 1e308, 1e308),
    ]
    monkeypatch.setattr(sqlite3, "connect", breaking_scan)
    files = _WatchedFiles()
    reader = stream_usage.Reader(files=_WatchedFilesOver(files, lines), directory=_STREAM)
    with pytest.raises(sqlite3.OperationalError, match="scan broke"):
        stream_usage.agent_session_matches(("A", "C"), reader)
    capsys.readouterr()
    assert transcript_notes.matched_sessions(["A", "C"], reader) == ()
    assert capsys.readouterr() == ("", "")
    assert files.directories and not any(path.exists() for path in files.directories)


def test_the_row_costs_of_asked_rows_need_no_state_that_grows_with_their_number():
    import tracemalloc

    def peak(count):
        lines = [
            _log_line(_request("A", agent=f"agent-{n}", cost_usd=float(n % 97)))
            for n in range(count)
        ]
        port = _LinePort(lines)
        tracemalloc.start()
        try:
            assert _lookup_over(port, ["A"]) == ("A",)
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    small, large = peak(3_000), peak(30_000)
    assert large <= 1.5 * small, (small, large)


# ── Task 3: the rows' state lives in scratch, behind a fixed working set ─────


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


def test_no_scratch_is_allocated_when_no_ids_are_asked():
    port = _LinePort([_log_line(_request("A"))])
    assert _lookup_over(port, []) == ()
    assert port.scratch_allocations == 0 and port.read_paths == []


def test_scratch_is_gone_after_a_normal_read_and_after_a_failed_one(tmp_path):
    files = _WatchedFiles()
    reader = stream_usage.Reader(files=files, directory=tmp_path)
    count = _stream_read._RESIDENT_ROWS * 3
    _write_stream(tmp_path, _many_rows(count))
    assert stream_usage.agent_session_matches(("A",), reader) == ("A",)
    failing = [*_many_rows(count), *[_log_line(_request("A", agent="x", cost_usd=1e308))] * 2]
    _write_stream(tmp_path, failing)
    # The session is left out for its row, and the lookup answers that, scratch released.
    assert stream_usage.agent_session_matches(("A",), reader) == ()
    assert len(files.directories) == 2
    assert not any(directory.exists() for directory in files.directories)
    # The state past the working set was in the directory while the lookup ran.
    assert all(held for held in files.held_at_close)


def test_a_small_stream_never_needs_the_scratch_directory(tmp_path):
    files = _WatchedFiles()
    _write_stream(tmp_path, _many_rows(3))
    reader = stream_usage.Reader(files=files, directory=tmp_path)
    assert stream_usage.agent_session_matches(("A",), reader) == ("A",)
    assert files.held_at_close == [[]]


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


def test_scratch_cleanup_is_attempted_on_every_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    lines = _many_rows(10)
    # use fails: the directory cannot hold a database, so the first write out of the working
    # set fails
    missing = _ScratchContext(tmp_path / "does" / "not" / "exist")
    with pytest.raises(Exception):
        _lookup_over(_ScriptedScratchPort(lines, missing), ["A"])
    assert (missing.entered, missing.exited) == (1, 1)
    # the read fails after a clean fold: nothing is published, and the scratch is still released
    read_fails = _ScratchContext(_fresh_directory(tmp_path, "read-fails"))
    with pytest.raises(OSError, match="read failed"):
        _lookup_over(
            _ScriptedScratchPort(lines, read_fails, failure=OSError(errno.EIO, "read failed")),
            ["A"],
        )
    assert (read_fails.entered, read_fails.exited) == (1, 1)
    # a row that cannot be built leaves its session out, and the scratch is released
    bad = _ScratchContext(_fresh_directory(tmp_path, "bad-row"))
    bad_lines = [*lines, *[_log_line(_request("A", cost_usd=1e308))] * 2]
    assert _lookup_over(_ScriptedScratchPort(bad_lines, bad), ["A"]) == ()
    assert (bad.entered, bad.exited) == (1, 1)
    # a scratch that cannot be allocated: the call raises, and nothing was read
    refused = _ScratchContext(tmp_path, enter_failure=OSError(errno.ENOSPC, "no space"))
    port = _ScriptedScratchPort(lines, refused)
    with pytest.raises(OSError, match="no space"):
        _lookup_over(port, ["A"])
    assert port.read_paths == []


def test_a_cleanup_failure_after_a_clean_fold_discards_the_matches(tmp_path):
    cleanup = _ScratchContext(tmp_path, exit_failure=OSError(errno.EIO, "cleanup refused"))
    port = _ScriptedScratchPort([_log_line(_request("A"))], cleanup)
    with pytest.raises(OSError, match="cleanup refused"):
        _lookup_over(port, ["A"])
    assert cleanup.exited == 1


def test_a_non_read_outcome_still_releases_the_scratch(tmp_path):
    context = _ScratchContext(tmp_path)
    port = _ScriptedScratchPort([], context, state=stream_usage.ReadState.NOTHING_RECEIVED)
    assert _lookup_over(port, ["A"]) == ()
    assert (context.entered, context.exited) == (1, 1)


def test_rows_pushed_out_of_the_working_set_still_merge_with_equal_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 4)
    filler = [_log_line(_request("A", run=f"other-{n}")) for n in range(40)]
    lines = [
        _log_line(_request("A", run=1, cost_usd=1e308)),
        *filler,
        _log_line(_request("A", run=1.0, cost_usd=1e308)),  # the same row as the first, by ==
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()  # one row by ==, so its costs overflow
    split = [
        _log_line(_request("A", run=1, cost_usd=1e308)),
        *filler,
        _log_line(_request("A", run=2, cost_usd=-1e308)),
    ]
    assert _lookup_over(_LinePort(split), ["A"]) == ("A",)


def test_a_late_record_reaches_the_row_a_float_made_overflow_hold(tmp_path, monkeypatch):
    """A row's held overflow only matters once a float arrives, and the state that remembers it has
    been through the scratch directory by then."""
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    spread = [_log_line(_request("A", run=f"other-{n}")) for n in range(12)]
    ints = [_log_line(_request("A", cost_usd=10**400)), _log_line(_request("A", cost_usd=10**400))]
    assert _lookup_over(_LinePort([*ints, *spread]), ["A"]) == ("A",)  # integers only: no failure
    assert _lookup_outcome([*ints, *spread, _log_line(_request("A", cost_usd=0.5))], ["A"]) == (
        _oracle_outcome([*ints, *spread, _log_line(_request("A", cost_usd=0.5))], ["A"])
    )


def test_a_row_whose_key_holds_nan_is_still_one_row_once_it_has_been_through_scratch():
    """JSON gives every `NaN` it reads as one shared float, and a dict finds a key by identity
    before equality, so `agents` folds two records whose key holds that `NaN` into one row and
    stops on their two costs. The lookup must keep them one row after the working set has written
    the row to scratch and read it back, or it points at a session `agents` cannot show."""
    nan_run = {"doubleValue": float("nan")}
    lines = [
        _log_line(_request("A", run=nan_run, cost_usd=1e308)),
        *_many_rows(_stream_read._RESIDENT_ROWS * 2),
        _log_line(_request("A", run=nan_run, cost_usd=1e308)),
    ]
    assert _oracle_outcome(lines, ["A"]) == ("raised", OverflowError)  # the standalone builder
    assert _lookup_outcome(lines, ["A"]) == ("value", ())  # `agents` leaves the session out


def _kind(outcome):
    """An outcome with the type of what it raised set aside."""
    return ("raised",) if outcome[0] == "raised" else outcome


def test_the_working_set_changes_no_answer(monkeypatch):
    import random

    keys = [dict(run=1), dict(run=1.0), dict(run=True), dict(run="r"), dict(agent="b"), {}]
    costs = [1e308, -1e308, 0.5, 1, "inf", "-inf", "x", 10**400]
    # A structured model is not here: `agents` reads it past, so the raw-row oracle below no longer
    # describes it, and the tests of the structured values hold the lookup to the projected rows.
    models = ["a", "b", 1, 2.5, True, None]
    generator = random.Random(1)
    for resident in (1, 2, 3, 64):
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
        for _ in range(150):
            lines = []
            for _ in range(generator.randint(1, 14)):
                session = generator.choice(["A", "A", "U"])
                # The unasked session's models are the one thing the lookup holds beyond
                # `agent_rows` of the asked ids (form two), so they stay buildable here.
                varied = session == "A" and generator.random() < 0.3
                # The unasked session's costs are ones `agents` cannot leave it out for, bar the
                # one too large for a float: a session left out beside is the recovery's, held by
                # `test_the_working_set_changes_no_answer_beside_a_session_agents_leaves_out`.
                cost = generator.choice(costs if session == "A" else [0.5, 1, "x", 10**400])
                lines.append(
                    _log_line(
                        _request(
                            session,
                            model=generator.choice(models) if varied else "m",
                            cost_usd=cost,
                            **generator.choice(keys),
                        )
                    )
                )
            for asked in (["A"], ["A", "U"]):
                # Which exception comes first depends on the order rows are checked in, and the
                # fixtures here fail in several ways at once: the answer is held to its kind.
                assert _kind(_lookup_outcome(lines, asked)) == _kind(
                    _form_one_oracle(lines, asked)
                ), (resident, lines, asked)


def test_the_working_set_changes_no_answer_beside_a_session_agents_leaves_out(monkeypatch):
    import random

    keys = [dict(run=1), dict(run=1.0), dict(run="r"), dict(agent="b"), dict(run=_UNHASHABLE), {}]
    costs = [1e308, -1e308, 0.5, 1, "inf", "-inf", 10**400]
    models = ["a", 1, "b", _UNHASHABLE]
    generator = random.Random(3)
    for _ in range(150):
        lines = []
        for _ in range(generator.randint(1, 14)):
            session = generator.choice(["A", "A", "U", "U"])
            lines.append(
                _log_line(
                    _request(
                        session,
                        model=generator.choice(models) if generator.random() < 0.3 else "m",
                        cost_usd=generator.choice(costs),
                        **generator.choice(keys),
                    )
                )
            )
        for asked in (["A"], ["A", "U"]):
            monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 1024)
            reference = _kind(_lookup_outcome(lines, asked))
            for resident in (1, 2, 3):
                monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
                assert _kind(_lookup_outcome(lines, asked)) == reference, (resident, lines, asked)


def test_read_log_lines_still_takes_a_list_and_returns_records_and_skipped():
    lines = [_log_line(_request("s1")), "not json", ""]
    parsed = stream_usage.read_log_lines(lines)
    assert isinstance(parsed, stream_usage.LogLines)
    assert len(parsed.records) == 1 and parsed.skipped == 1  # a blank line is not counted


def _write_stream(directory, logs, metrics=None, *, raw_logs=None):
    (directory / "logs.jsonl").write_bytes(
        raw_logs if raw_logs is not None else "\n".join(logs).encode() + b"\n"
    )
    if metrics is not None:
        (directory / "metrics.jsonl").write_bytes("\n".join(metrics).encode() + b"\n")


def _default_reader(directory):
    return stream_usage.Reader(files=stream_usage.Files(), directory=directory)


def test_default_files_report_equals_the_legacy_path_on_the_parity_fixture():
    data = Path(__file__).resolve().parent / "stream_parity"
    logs = (data / "logs.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    metrics = (data / "metrics.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    for options in ({}, {"comparison": ("session.id", "83a3a897-661c-46fa-a2be-a94d37f013e1",
                                         "56258bcf-fe22-4a20-aace-46d5dd412ec7")}):
        result = stream_usage.read_report_result(_default_reader(data), **options)
        expected = _batch_report(logs, metrics, **options)
        assert result.state is stream_usage.ReadState.READ
        assert repr(result.report) == repr(expected)
        assert _rendered(result.report) == _rendered(expected)
        assert _rendered(result.report)[0]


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


def test_stand_in_port_is_called_once_per_file_in_order():
    logs = [_log_line(_request("s1", cost_usd=0.5))]
    metrics = [_metric_line(("s1", 0.5))]
    port = _Port(**{"logs.jsonl": _read(logs), "metrics.jsonl": _read(metrics)})
    result = stream_usage.read_report_result(_reader_over(port))
    assert port.calls == ["logs.jsonl", "metrics.jsonl"]
    assert repr(result.report) == repr(_batch_report(logs, metrics))
    failed = _Port(**{"logs.jsonl": stream_usage.ReadOutcome(
        state=stream_usage.ReadState.UNOPENABLE, reason="Permission denied")})
    answer = stream_usage.read_report_result(_reader_over(failed))
    assert failed.calls == ["logs.jsonl"]
    assert (answer.state, answer.report, answer.reason) == (
        stream_usage.ReadState.UNOPENABLE, None, "Permission denied")


def test_overridden_read_outcome_is_honoured(tmp_path):
    _write_stream(tmp_path, [_log_line(_request("on-disk"))])
    seen = []

    class Override(stream_usage.Files):
        def read_outcome(self, path):
            seen.append(path.name)
            if path.name == "logs.jsonl":
                return _read([_log_line(_request("overridden"))])
            return stream_usage.ReadOutcome(state=stream_usage.ReadState.NOTHING_RECEIVED)

    report = stream_usage.read_report_result(
        stream_usage.Reader(files=Override(), directory=tmp_path)
    ).report
    assert [row.session_id for row in report.rows] == ["overridden"]
    assert seen == ["logs.jsonl", "metrics.jsonl"]


def test_a_read_outcome_wrapped_on_the_class_is_honoured(tmp_path, monkeypatch):
    # A spy that wraps the method with `functools.wraps` takes on its name and module, so a port
    # judged by those alone still looks unmodified. It is modified: the reports must call it, once
    # per file, as the whole-file path did. The class is patched because a patched class is the
    # case; there is no seam that stands for it.
    import functools

    _write_stream(tmp_path, [_log_line(_request("s1"))], [_metric_line(("s1", 0.5))])
    original = stream_usage.Files.read_outcome
    seen = []

    @functools.wraps(original)
    def spy(self, path):
        seen.append(path.name)
        return original(self, path)

    monkeypatch.setattr(stream_usage.Files, "read_outcome", spy)
    report = stream_usage.read_report_result(_default_reader(tmp_path)).report
    assert seen == ["logs.jsonl", "metrics.jsonl"]
    assert [row.session_id for row in report.rows] == ["s1"]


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


def test_random_streams_report_as_the_whole_file_path_reports_them(tmp_path):
    # The hand-picked cases above each hold one rule. These hold all of them at once, on streams
    # no case chose: the fold and the default port must give the whole-file path's report, its
    # rendered text and JSON, or the same error.
    generator = random.Random(2027)
    for attempt in range(400):
        logs, metrics, options = (
            _random_logs(generator), _random_metrics(generator), _random_options(generator)
        )
        expected = _assert_same_report(logs, metrics, **options)
        directory = tmp_path / str(attempt)
        directory.mkdir()
        _write_stream(directory, logs, metrics)
        read = _outcome(
            lambda: stream_usage.read_report_result(_default_reader(directory), **options)
        )
        assert read[0] == expected[0], (logs, metrics, options, read, expected)
        if expected[0] == "raised":
            assert read[1:] == expected[1:], (logs, metrics, options)
            continue
        assert repr(read[1].report) == repr(expected[1]), (logs, metrics, options)
        prefix = options.get("prefix")
        assert _rendered(read[1].report, prefix) == _rendered(expected[1], prefix)


def test_failed_logs_read_returns_no_report_and_never_reads_metrics(tmp_path):
    (tmp_path / "logs.jsonl").mkdir()
    (tmp_path / "metrics.jsonl").write_text(_metric_line(("s1", 1.0)) + "\n")
    files = stream_usage.Files()
    opened = []
    real = files._fold_outcome
    files._fold_outcome = lambda path, new_fold: (opened.append(path.name), real(path, new_fold))[1]
    result = stream_usage.read_report_result(stream_usage.Reader(files=files, directory=tmp_path))
    assert result.report is None
    assert result.state is stream_usage.ReadState.UNOPENABLE
    assert result.reason == stream_usage.Files().read_outcome(tmp_path / "logs.jsonl").reason
    assert opened == ["logs.jsonl"]


def test_failed_metrics_read_keeps_the_logs_report_without_partial_checks(tmp_path):
    _write_stream(tmp_path, [_log_line(_request("s1", cost_usd=0.5))])
    (tmp_path / "metrics.jsonl").mkdir()
    expected = stream_usage.Files().read_outcome(tmp_path / "metrics.jsonl")
    report = stream_usage.read_report_result(_default_reader(tmp_path)).report
    assert [row.session_id for row in report.rows] == ["s1"]
    assert report.metrics_state is expected.state is stream_usage.ReadState.UNOPENABLE
    assert report.metrics_reason == expected.reason
    assert report.metrics_check is None
    assert report.skipped_metric_lines == 0


def test_late_contributions_after_long_runs_of_irrelevant_lines_are_counted(tmp_path):
    noise = ["garbage", "", "{"] * 400
    logs = [*noise, _log_line(_request("s1", cost_usd=1.0)), *noise,
            _log_line(_request("s2", agent="late", cost_usd=2.0)), *noise]
    metrics = [*noise, _metric_line(("s1", 1.0)), *noise, _metric_line(("s2", 2.5)), *noise]
    _write_stream(tmp_path, logs, metrics)
    for options in ({}, {"where": (("agent.name", "late"),)}, {"prefix": "team"}):
        result = stream_usage.read_report_result(_default_reader(tmp_path), **options)
        expected = _batch_report(logs, metrics, **options)
        assert repr(result.report) == repr(expected)
    full = stream_usage.read_report_result(_default_reader(tmp_path)).report
    assert sorted(row.session_id for row in full.rows) == ["s1", "s2"]
    assert full.skipped_lines > 0 and full.skipped_metric_lines > 0
    assert {c.session_id: c.metric_cost_usd for c in full.metrics_check} == {"s1": 1.0, "s2": 2.5}


def test_raw_u2028_and_vertical_tab_keep_the_base_counts(tmp_path):
    plain = _log_line(_request("s1"))
    line_separator = _log_line(_request("s2", agent="a\u2028b")).replace("\\u2028", "\u2028")
    vertical_tab = _log_line(_request("s3", agent="a\x0bb")).replace("\\u000b", "\x0b")
    assert "\u2028" in line_separator and "\x0b" in vertical_tab
    _write_stream(tmp_path, [plain, line_separator, vertical_tab])
    report = stream_usage.read_report_result(_default_reader(tmp_path)).report
    assert [row.session_id for row in report.rows] == ["s1"]
    assert report.skipped_lines == 4
    assert "1 agent row(s), 4 unreadable line(s) skipped." in stream_usage.render(
        report.rows, report.subagent_rows, report.metrics_check, report.skipped_lines,
        report.compare, prefix=None, skipped_metric_lines=report.skipped_metric_lines,
        subagents_filtered_out=report.subagents_filtered_out,
        metrics_state=report.metrics_state, metrics_reason=report.metrics_reason,
        directory=tmp_path,
    )


def test_transcript_notes_still_reads_materialised_lines(tmp_path):
    from ka_telemetry import transcript_notes

    _write_stream(tmp_path, [_log_line(_request("s1")), _log_line(_request("s2", agent="x"))])
    files = stream_usage.Files()
    outcome = files.read_outcome(tmp_path / "logs.jsonl")
    assert isinstance(outcome.lines, tuple) and len(outcome.lines) == 2
    reader = stream_usage.Reader(files=files, directory=tmp_path)
    assert transcript_notes.matched_sessions(["s2", "s9", "s1"], reader) == ("s2", "s1")

# ── Stored collision searches: bounded memory and unchanged row identity ────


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
            store = _stream_read._ScratchRowChecks(Path(directory))
            try:
                database = store._opened()
                keys = []
                expected = []
                for number in range(1, count + 1):
                    record = _accepted_collision_record(number, cost=number + 0.5)
                    key = _stream_read._row_key(record, None)
                    check = _stream_read._RowCheck()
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
            key = _stream_read._row_key(_accepted_collision_record(count + 1), None)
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


def test_absent_colliding_key_search_uses_bounded_memory(collision_store):
    small = _collision_search_peak(collision_store, 4096, present=False)
    large = _collision_search_peak(collision_store, 40960, present=False)
    print(f"absent collision peaks: {small}, {large}")
    assert large <= small * 1.5, (small, large)


def test_late_colliding_key_search_uses_bounded_memory(collision_store):
    small = _collision_search_peak(collision_store, 4096, present=True)
    large = _collision_search_peak(collision_store, 40960, present=True)
    print(f"late collision peaks: {small}, {large}")
    assert large <= small * 1.5, (small, large)


@pytest.mark.parametrize("representation", [1.0, True])
def test_equal_keys_share_state_before_and_after_spill(tmp_path, representation):
    store = _stream_read._ScratchRowChecks(tmp_path)
    try:
        records = tuple(stream_usage.read_log_lines([
            _log_line(_request("A", run=run, cost_usd=cost))
        ]).records[0] for run, cost in [(1, 2), (representation, 3), (representation, 7)])
        key = _stream_read._row_key(records[0], None)
        equal_key = _stream_read._row_key(records[1], None)
        assert key == equal_key and type(key[1]) is not type(equal_key[1])
        for record in records[:2]:
            store.add(_stream_read._row_key(record, None), record)
        assert len(store._resident) == 1
        assert _check_totals(store._resident[key][1])[_COST_TOTAL_INDEX] == 5
        store._push_out(keep=0)
        row_id = store._stored(equal_key)[0]
        assert _check_totals(store._stored(equal_key)[1])[_COST_TOTAL_INDEX] == 5
        store.add(equal_key, records[2])
        assert len(store._resident) == 1 and store._resident[key][0] == row_id
        assert _check_totals(store._resident[key][1])[_COST_TOTAL_INDEX] == 12
        store._push_out(keep=0)
        restored_id, check = store._stored(key)
        assert restored_id == row_id and _check_totals(check)[_COST_TOTAL_INDEX] == 12
        assert store._database.execute("SELECT count(*) FROM rows").fetchone() == (1,)
    finally:
        store.close()


def test_distinct_colliding_rows_keep_independent_state_through_repeated_spill(tmp_path):
    store = _stream_read._ScratchRowChecks(tmp_path)
    records = [_accepted_collision_record(n, cost=n) for n in range(1, 4)]
    keys = [_stream_read._row_key(record, None) for record in records]
    try:
        assert keys[0] != keys[1] and len({hash(key) for key in keys}) == 1
        for key, record in zip(keys, records):
            store.add(key, record)
        assert len(store._resident) == 3
        resident_costs = [
            _check_totals(store._resident[key][1])[_COST_TOTAL_INDEX] for key in keys
        ]
        assert resident_costs == [1, 2, 3]
        store._push_out(keep=0)
        traversal = list(store._database.execute(
            "SELECT id, key FROM rows WHERE bucket = ?", (hash(keys[0]),)
        ))
        early_id, early_encoded = traversal[0]
        late_id, late_encoded = traversal[-1]
        early, late = store._loaded_key(early_encoded), store._loaded_key(late_encoded)
        assert early_id != late_id
        assert store._stored(early)[0] == early_id and store._stored(late)[0] == late_id
        assert store._stored(_stream_read._row_key(_accepted_collision_record(4), None)) is None
        before = {key: _check_totals(store._stored(key)[1]) for key in keys}
        late_record = records[keys.index(late)]
        store.add(late, late_record)
        store._push_out(keep=0)
        for key in keys:
            row_id, check = store._stored(key)
            assert row_id == dict((store._loaded_key(blob), rid) for rid, blob in traversal)[key]
            factor = 2 if key == late else 1
            assert _check_totals(check) == tuple(value * factor for value in before[key])
        store.add(late, late_record)
        store._push_out(keep=0)
        assert store._stored(late)[0] == late_id
        assert _check_totals(store._stored(late)[1]) == tuple(value * 3 for value in before[late])
    finally:
        store.close()


def test_stored_misses_cover_unopened_empty_and_nonmatching_buckets(tmp_path):
    store = _stream_read._ScratchRowChecks(tmp_path)
    key = _stream_read._row_key(_accepted_collision_record(1), None)
    try:
        assert store._stored(key) is None
        assert store._database is None and list(tmp_path.iterdir()) == []
        store._opened()
        assert store._stored(key) is None
        record, = stream_usage.read_log_lines([_log_line(_request("other-session"))]).records
        other = _stream_read._row_key(record, None)
        assert hash(other) != hash(key)
        store.add(other, record)
        store._push_out(keep=0)
        assert store._stored(key) is None
    finally:
        store.close()


class _ComparedTuple(tuple):
    __hash__ = tuple.__hash__

    def __new__(cls, key):
        instance = super().__new__(cls, key)
        instance.compared = []
        return instance

    def __eq__(self, other):
        self.compared.append(other)
        return tuple.__eq__(self, other)


def test_colliding_miss_checks_the_complete_bucket(collision_store):
    with collision_store(5) as (store, keys, _):
        key = _ComparedTuple(_stream_read._row_key(_accepted_collision_record(6), None))
        assert store._stored(key) is None
        assert len(key.compared) == 5
        assert sorted(key.compared) == sorted(keys)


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


@pytest.mark.parametrize("failure", ["consumption", "restoration"])
def test_stored_scan_failures_propagate_without_partial_results(collision_store, failure):
    import pickle

    with collision_store(3) as (store, keys, _):
        traversal = list(store._database.execute(
            "SELECT id, key, state FROM rows WHERE bucket = ?", (hash(keys[0]),)
        ))
        row_id, encoded, _ = traversal[-1]
        key = store._loaded_key(encoded)
        watched = _ObservedSearchRows(fail_after=1 if failure == "consumption" else None)
        store._database.row_factory = watched
        if failure == "restoration":
            store._database.execute(
                "UPDATE rows SET state = ? WHERE id = ?", (b"not a pickle", row_id)
            )
        error = OSError if failure == "consumption" else pickle.UnpicklingError
        with pytest.raises(error):
            store._stored(key)
        if failure == "consumption":
            assert list(watched.searches.values()) == [1]
        watched.assert_released()
        assert store._database.execute("SELECT count(*) FROM rows").fetchone() == (3,)


@pytest.mark.parametrize("exit_kind", ["miss", "early", "late", "consumption", "restoration"])
def test_stored_search_releases_cursor_on_every_exit(collision_store, exit_kind):
    import pickle

    with collision_store(3) as (store, keys, expected):
        traversal = list(store._database.execute(
            "SELECT id, key, state FROM rows WHERE bucket = ?", (hash(keys[0]),)
        ))
        row = traversal[0] if exit_kind == "early" else traversal[-1]
        key = store._loaded_key(row[1])
        if exit_kind == "miss":
            key = _stream_read._row_key(_accepted_collision_record(4), None)
        if exit_kind == "restoration":
            store._database.execute("UPDATE rows SET state = ? WHERE id = ?", (b"bad", row[0]))
        watched = _ObservedSearchRows(fail_after=1 if exit_kind == "consumption" else None)
        store._database.row_factory = watched
        if exit_kind in ("consumption", "restoration"):
            error = OSError if exit_kind == "consumption" else pickle.UnpicklingError
            with pytest.raises(error):
                store._stored(key)
        else:
            result = store._stored(key)
            if exit_kind == "miss":
                assert result is None
            else:
                assert result[0] == row[0]
                assert _check_totals(result[1]) == expected[keys.index(key)]
        watched.assert_released()
        watched.fail_after = None
        store._database.execute(
            "UPDATE rows SET state = ? WHERE id = ?", (traversal[0][2], row[0])
        )
        assert store._stored(key if exit_kind != "miss" else keys[0]) is not None
        watched.assert_released()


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


def test_collision_scan_failure_releases_real_lookup_scratch(tmp_path):
    import sqlite3
    import sys

    watched = _ObservedSearchRows(fail_after=1)
    files = _ObservedCollisionFiles(watched)
    records = [
        _log_line(_request("A", run=n * sys.hash_info.modulus))
        for n in range(1, _stream_read._RESIDENT_ROWS + 3)
    ]
    _write_stream(tmp_path, records)
    reader = stream_usage.Reader(files=files, directory=tmp_path)
    with pytest.raises(OSError, match="collision scan failed"):
        stream_usage.agent_session_matches(("A",), reader)
    assert files.databases
    for database in files.databases:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            database.execute("SELECT count(*) FROM rows")
    assert files.directories and not any(path.exists() for path in files.directories)
    assert all(files.held_at_close)
    assert list(watched.searches.values()) == [1]
    watched.assert_released()


# ── A line of the wrong shape is absent from the report, under every option ─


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


def test_a_rejected_line_among_valid_ones_leaves_the_report_unchanged():
    bad = _rejected_line(_request("s2", agent="a2", cost_usd=9.0), _completed("s2", "general"))
    with_bad = [_VALID_AMONG[0], bad, _VALID_AMONG[1], bad, _VALID_AMONG[2]]

    shown_with, tally_with = _report_without_the_tally(with_bad, _METRICS)
    shown_without, tally_without = _report_without_the_tally(_VALID_AMONG, _METRICS)

    assert (tally_without, tally_with) == (0, 2)
    assert shown_with == shown_without
    assert stream_usage.read_log_lines(with_bad).skipped == 2
    assert stream_usage.read_log_lines(_VALID_AMONG).skipped == 0
    batch = _batch_report(with_bad, _METRICS)
    assert repr(_fold_report(with_bad, _METRICS)) == repr(batch)


def test_a_stream_of_only_rejected_lines_gives_an_empty_report_and_a_tally():
    only_bad = [_rejected_line(), _rejected_line(_completed("s1", "general")), _rejected_line()]

    report = _assert_same_report(only_bad)[1]

    assert report.rows == () and report.subagent_rows == ()
    assert report.skipped_lines == 3


def test_a_rejected_line_with_a_matching_record_adds_nothing_under_where():
    where = (("session.id", "s2"),)
    bad = _rejected_line(_request("s2", agent="a2", cost_usd=9.0))
    with_bad = [_VALID_AMONG[0], bad, _VALID_AMONG[1]]
    without_bad = [_VALID_AMONG[0], _VALID_AMONG[1]]

    shown_with, tally = _report_without_the_tally(with_bad, where=where)
    shown_without, _ = _report_without_the_tally(without_bad, where=where)

    assert tally == 1 and shown_with == shown_without
    only_bad = _assert_same_report([bad], where=where)[1]
    assert only_bad.rows == () and only_bad.skipped_lines == 1


def test_a_rejected_line_with_a_labelled_record_adds_nothing_under_a_label_prefix():
    labelled = _request("s9", agent="a9", cost_usd=9.0, **{"team.name": "zeta"})
    bad = _rejected_line(labelled)
    kept = _log_line(_request("s2", agent="a2", cost_usd=1.5, **{"team.name": "alpha"}))
    with_bad = [kept, bad, _VALID_AMONG[2]]
    without_bad = [kept, _VALID_AMONG[2]]

    shown_with, tally = _report_without_the_tally(with_bad, prefix="team")
    shown_without, _ = _report_without_the_tally(without_bad, prefix="team")

    assert tally == 1 and shown_with == shown_without
    labels = [row.labels for row in _assert_same_report(with_bad, prefix="team")[1].rows]
    assert {"team.name": "alpha"} in labels
    assert all(row_labels.get("team.name") != "zeta" for row_labels in labels)
    # The control: read from a line of the right shape, the same record is a labelled row.
    readable = _assert_same_report([kept, _log_line(labelled)], prefix="team")[1]
    assert {"team.name": "zeta"} in [row.labels for row in readable.rows]


def test_a_rejected_line_adds_nothing_to_a_comparison():
    comparison = ("arm", "a", "b")
    bad = _rejected_line(
        _request("s8", **{"arm": "b"}, cost_usd=9.0), _request("s8", **{"arm": "a"}, cost_usd=9.0)
    )
    base = [
        _log_line(_request("s1", **{"arm": "a"}, cost_usd=0.5)),
        _log_line(_request("s2", **{"arm": "b"}, cost_usd=1.5)),
    ]
    with_bad = [base[0], bad, base[1]]

    shown_with, tally = _report_without_the_tally(with_bad, comparison=comparison)
    shown_without, _ = _report_without_the_tally(base, comparison=comparison)

    assert tally == 1 and shown_with == shown_without
    compared = _assert_same_report(with_bad, comparison=comparison)[1].compare
    assert (compared.a.run_count, compared.b.run_count) == (1, 1)


# ── agents recovery, Task 1: the private attempt — one read, one replayable copy ─────────────────


def _attempt_over(reader, **options):
    """The private attempt `agents` makes, over `reader`, with the options a bare call has."""
    options = {"prefix": None, "where": (), "comparison": None, **options}
    return _stream_read._agents_read(reader, **options)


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


def test_original_returns_the_report_the_strict_read_returns(tmp_path):
    reader = _agents_stream(tmp_path, _REFERENCE_LINES, [_metric_line(("s1", 0.875))])
    for options in (
        {},
        {"prefix": "team"},
        {"where": (("session.id", "s1"),)},
        {"comparison": ("session.id", "s1", "s2")},
    ):
        with _attempt_over(reader, **options) as attempt:
            result = attempt.original()
        strict = _stream_read._read_report(
            reader, **{"prefix": None, "where": (), "comparison": None, **options}
        )
        assert result.state is stream_usage.ReadState.READ
        assert repr(result) == repr(strict)


@pytest.mark.parametrize(
    "lines",
    [
        [_log_line(_request("B", cost_usd=1e308), _request("B", cost_usd=1e308))],
        [_log_line(_request("B", model="m"), _request("B", model=7))],
    ],
    ids=["overflowing costs", "text and number models"],
)
def test_original_raises_what_the_strict_read_raises(tmp_path, lines):
    reader = _agents_stream(tmp_path, lines)
    strict = _outcome(lambda: _stream_read._read_report(
        reader, prefix=None, where=(), comparison=None))
    with _attempt_over(reader) as attempt:
        assert _outcome(attempt.original) == strict
    assert strict[0] == "raised"


def test_a_failed_logs_read_yields_the_existing_state_and_no_report(tmp_path):
    (tmp_path / "logs.jsonl").mkdir()
    cases = {
        "open": (_FakePath(open_error=PermissionError(13, "Permission denied")),
                 stream_usage.ReadState.UNOPENABLE, "Permission denied"),
        "mid-read": (_FakePath(_FakeHandle([b"{}\n"], read_error=OSError(errno.EIO, "io"))),
                     stream_usage.ReadState.UNOPENABLE, "io"),
        "close": (_FakePath(_FakeHandle([b"{}\n"], close_error=OSError(errno.EIO, "closed"))),
                  stream_usage.ReadState.UNOPENABLE, "closed"),
    }
    for name, (path, state, reason) in cases.items():
        with _attempt_over(_fake_reader(path)) as attempt:
            result = attempt.original()
        assert (result.state, result.report, result.reason) == (state, None, reason), name
    with _attempt_over(_default_reader(tmp_path / "nowhere")) as attempt:
        result = attempt.original()
    assert (result.state, result.report) == (stream_usage.ReadState.NOTHING_RECEIVED, None)


def test_metrics_are_not_read_after_a_failed_logs_read():
    metrics = _FakePath(_FakeHandle([b""]))
    broken = _FakePath(open_error=PermissionError(13, "Permission denied"))
    with _attempt_over(_fake_reader(broken, metrics)) as attempt:
        attempt.original()
    assert metrics.opened == 0


@pytest.mark.parametrize(
    "metrics",
    [
        _FakePath(_FakeHandle([_metric_line(("s1", 0.5)).encode() + b"\n"])),
        _FakePath(open_error=FileNotFoundError(2, "No such file"),
                  stat_error=FileNotFoundError(2, "No such file")),
        _FakePath(open_error=PermissionError(13, "Permission denied")),
        _FakePath(open_error=PermissionError(13, "Permission denied"),
                  stat_error=PermissionError(13, "Permission denied")),
    ],
    ids=["read", "absent", "unopenable", "uninspectable"],
)
def test_metrics_are_read_at_most_once(metrics):
    with _attempt_over(_fake_reader(_logs_path([_log_line(_request("s1"))]), metrics)) as attempt:
        attempt.original()
        first = attempt.metrics()
        assert attempt.metrics() is first
    assert metrics.opened == 1


def test_the_source_log_is_read_once_on_the_default_and_the_stand_in_port(tmp_path, monkeypatch):
    reader = _agents_stream(tmp_path, [_log_line(_request("s1"))])
    seen = []
    original = stream_usage.Files._fold_outcome

    def spy(self, path, new_fold):
        seen.append(path.name)
        return original(self, path, new_fold)

    monkeypatch.setattr(stream_usage.Files, "_fold_outcome", spy)
    with _attempt_over(reader) as attempt:
        attempt.original()
        attempt.original()
    assert seen == ["logs.jsonl", "metrics.jsonl"]

    port = _ScratchPort(**{"logs.jsonl": _read([_log_line(_request("s1"))]),
                           "metrics.jsonl": stream_usage.ReadOutcome(
                               state=stream_usage.ReadState.NOTHING_RECEIVED)})
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        attempt.original()
    assert port.calls == ["logs.jsonl", "metrics.jsonl"]


def test_replay_keeps_every_logical_line_in_arrival_order(tmp_path):
    record = _log_line(_request("s1", model="two\nlines"))
    mixed = _log_line(_request("s1"), _completed("s1"), {"event.name": "other"})
    several = _log_line(_request("s1"), _request("s2"), _request("s3"))
    pieces = [record, "", "garbage {", mixed, several, "é€\U0001f600", record]
    data = "\r\n".join(pieces).encode() + b"\x80\xff\r"
    (tmp_path / "logs.jsonl").write_bytes(data)
    expected = data.decode("utf-8", errors="replace").splitlines()
    with _attempt_over(_default_reader(tmp_path)) as attempt:
        attempt.original()
        assert list(attempt.replay()) == expected
        assert list(attempt.replay()) == expected  # replayable more than once
    (tmp_path / "logs.jsonl").write_bytes(b"")
    with _attempt_over(_default_reader(tmp_path)) as attempt:
        attempt.original()
        assert list(attempt.replay()) == []


def test_replay_keeps_a_line_a_stand_in_port_hands_over_exactly():
    odd = "lone surrogate \ud800 and   stay as given"
    port = _ScratchPort(**{"logs.jsonl": _read(["a", "", odd]),
                           "metrics.jsonl": stream_usage.ReadOutcome(
                               state=stream_usage.ReadState.NOTHING_RECEIVED)})
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        assert list(attempt.replay()) == ["a", "", odd]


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


def test_scratch_is_removed_on_normal_exit_and_on_a_raise(tmp_path, monkeypatch):
    made = _watch_scratch(monkeypatch)
    reader = _agents_stream(tmp_path, [_log_line(_request("s1"))])
    with _attempt_over(reader) as attempt:
        attempt.original()
        assert made[-1].is_dir()
    assert not made[-1].exists()

    overflowing = _agents_stream(
        tmp_path, [_log_line(_request("B", cost_usd=1e308), _request("B", cost_usd=1e308))])
    with pytest.raises(OverflowError):
        with _attempt_over(overflowing) as attempt:
            attempt.original()
    assert not made[-1].exists()

    with pytest.raises(RuntimeError, match="body"):
        with _attempt_over(reader):
            raise RuntimeError("body")
    assert not made[-1].exists()
    assert len(made) == 3


def test_a_scratch_io_error_propagates(tmp_path, monkeypatch):
    monkeypatch.setattr(
        stream_usage.Files, "temporary_directory",
        lambda self: _ScratchContext(tmp_path / "does" / "not" / "exist"),
    )
    reader = _agents_stream(tmp_path, [_log_line(_request("s1"))])
    with pytest.raises(OSError):
        with _attempt_over(reader) as attempt:
            attempt.original()


def test_a_scratch_write_failure_is_not_a_failed_read(tmp_path, monkeypatch):
    reader = _agents_stream(tmp_path, [_log_line(_request("s1"))])

    def refuse(self, line):
        raise OSError(errno.ENOSPC, "no space left")

    monkeypatch.setattr(_stream_read._ReplayWriter, "write", refuse)
    with pytest.raises(OSError, match="no space left"):
        with _attempt_over(reader) as attempt:
            attempt.original()


def test_memory_does_not_grow_with_the_file(tmp_path):
    import tracemalloc

    def peak(count):
        _write_stream(tmp_path, [_log_line(_request("s1", cost_usd=0.5))] * count)
        tracemalloc.start()
        try:
            with _attempt_over(_default_reader(tmp_path)) as attempt:
                attempt.original()
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    small, large = peak(2_000), peak(20_000)
    assert large <= 1.5 * small, (small, large)


# ── agents recovery, Task 2: a fold that drops a session's requests ──────────────────────────────

# One entry per physical line: a list of records, or a text for a line that is not an export.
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
    fold = _stream_read._ReportFold(**options)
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


def test_a_fold_with_no_exclusion_is_unchanged():
    lines = _stream_lines(_EXCLUSION_STREAM)
    for options in _EXCLUSION_OPTIONS:
        _assert_same_report(lines, None, **options)  # the default fold is the whole-file oracle's


@pytest.mark.parametrize(
    "excluded", [{"B"}, {"A", "C"}, {None}, {"B", None}, {"A", "B", "C", None}]
)
def test_excluding_a_session_equals_removing_its_request_records(excluded):
    excluded = frozenset(excluded)
    full = _stream_lines(_EXCLUSION_STREAM)
    removed = _stream_lines(_EXCLUSION_STREAM, without=excluded)
    for options in _EXCLUSION_OPTIONS:
        assert repr(_excluding_report(full, excluded=excluded, **options)) == repr(
            _excluding_report(removed, **options)
        ), options


def test_exclusion_leaves_the_unreadable_line_count_alone():
    entries = [[_request("B", cost_usd=1e308)], "garbage {", [_request("A")], [_request("B")]]
    report = _excluding_report(_stream_lines(entries), excluded=frozenset({"B"}))
    assert report.skipped_lines == 1  # the two lines holding only B's requests are not unreadable
    assert [row.session_id for row in report.rows] == ["A"]


def test_subagent_completed_records_of_an_excluded_session_stay():
    entries = [[_request("A"), _request("B")], [_completed("B"), _completed("A")]]
    full, removed = _stream_lines(entries), _stream_lines(entries, without={"B"})
    kept = _excluding_report(full, excluded=frozenset({"B"}))
    assert sorted(row.session_id for row in kept.subagent_rows) == ["A", "B"]
    for options in ({}, {"where": (("session.id", "A"),)}, {"where": (("session.id", "B"),)}):
        assert repr(_excluding_report(full, excluded=frozenset({"B"}), **options)) == repr(
            _excluding_report(removed, **options)
        )


def test_comparison_sides_are_computed_without_the_excluded_session():
    # Costs that only cancel in one order: a subtotal taken out of, or regrouped into, a side would
    # round differently from the side built from the surviving records alone.
    entries = [
        [_request("A", cost_usd=1e16, arm="x")],
        [_request("B", cost_usd=0.3, arm="x")],
        [_request("A", cost_usd=1.0, arm="x")],
        [_request("B", cost_usd=1e16, arm="x")],
        [_request("A", cost_usd=-1e16, arm="x")],
        [_request("C", cost_usd=0.1, arm="y")],
    ]
    comparison = ("arm", "x", "y")
    kept = _excluding_report(
        _stream_lines(entries), excluded=frozenset({"B"}), comparison=comparison
    )
    base = _excluding_report(_stream_lines(entries, without={"B"}), comparison=comparison)
    assert repr(kept.compare) == repr(base.compare)
    assert kept.compare.a.totals.cost_usd == base.compare.a.totals.cost_usd == 1.0


def test_a_resource_only_session_id_is_not_an_exclusion_key():
    entries = [[_request(_MISSING, cost_usd=3.0)], [_request("B", cost_usd=1.0)]]
    lines = _stream_lines(entries, resource={"session.id": "R"})
    unchanged = _excluding_report(lines)
    assert repr(_excluding_report(lines, excluded=frozenset({"R"}))) == repr(unchanged)
    gone = _excluding_report(lines, excluded=frozenset({None}))
    assert [row.session_id for row in gone.rows] == ["B"]


def test_an_excluded_key_absent_from_the_stream_changes_nothing():
    lines = _stream_lines(_EXCLUSION_STREAM)
    for excluded in (frozenset(), frozenset({"nobody"})):
        assert repr(_excluding_report(lines, excluded=excluded)) == repr(_excluding_report(lines))


def test_a_session_id_that_cannot_be_hashed_is_no_exclusion_key_and_fails_as_before():
    lines = [_log_line({"event.name": "api_request", "session.id": ["l"], "cost_usd": 1.0})]
    for excluded in (frozenset(), frozenset({"A"})):
        assert _outcome(lambda: _excluding_report(lines, excluded=excluded)) == _outcome(
            lambda: _excluding_report(lines)
        )


# ── agents recovery, Task 3: which sessions `agents` cannot put together ─────────────────────────

_FIGURES = stream_usage.SUMMED_FIELDS
_BIG = 1e308


def _diagnosis(entries, **options):
    options = {"prefix": None, "where": (), **options}
    return _stream_read._diagnose(_stream_lines(entries), **options)


def _named(diagnosis):
    """What the diagnosis says to print: each named session with its figures and its models."""
    return {
        found.session_id: (found.figures_not_added_up, found.models_not_compared)
        for found in diagnosis.left_out
    }


def _pair(session="B", **fields):
    """Two requests of one row, each carrying `fields`."""
    return [_request(session, **fields), _request(session, **fields)]


@pytest.mark.parametrize("figure", _FIGURES)
def test_two_values_of_1e308_in_one_row_fail_that_figure(figure):
    found = _diagnosis([_pair(**{figure: _BIG})])
    assert found.excluded == {"B"}
    assert _named(found) == {"B": ((figure,), False)}


def test_several_figures_fail_together_in_the_fixed_order():
    found = _diagnosis([_pair(**{figure: _BIG for figure in reversed(_FIGURES)})])
    assert _named(found) == {"B": (_FIGURES, False)}
    some = _diagnosis([_pair(duration_ms=_BIG, cost_usd=_BIG, input_tokens=_BIG)])
    assert _named(some) == {"B": (("input_tokens", "cost_usd", "duration_ms"), False)}


@pytest.mark.parametrize(
    "values",
    [
        (math.inf, -math.inf),
        (-math.inf, math.inf),
        ("Infinity", "-Infinity"),
        (math.inf, 1.0, -math.inf),
    ],
)
def test_plus_and_minus_infinity_in_one_row_fail_the_figure(values):
    found = _diagnosis([[_request("B", cost_usd=value) for value in values]])
    assert _named(found) == {"B": (("cost_usd",), False)}


def test_two_whole_number_costs_of_10_to_the_308_fail_cost_usd():
    # Each converts to a float; their total as a whole number does not.
    found = _diagnosis([_pair(cost_usd=10**308)])
    assert _named(found) == {"B": (("cost_usd",), False)}


def test_1e308_1e308_minus_1e308_in_arrival_order_fails_but_other_orders_are_the_totals_own():
    def costs(*values):
        return _diagnosis([[_request("B", cost_usd=value) for value in values]])

    assert _named(costs(_BIG, _BIG, -_BIG)) == {"B": (("cost_usd",), False)}
    assert _named(costs(_BIG, -_BIG, _BIG)) == {}
    assert _named(costs(-_BIG, _BIG, _BIG)) == {}


def test_pure_integer_non_cost_totals_beyond_float_range_are_not_a_failure():
    found = _diagnosis([_pair(input_tokens=10**308, output_tokens=10**400)])
    assert found.excluded == frozenset() and found.left_out == ()


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan])
def test_a_single_infinity_minus_infinity_or_nan_is_not_in_the_class(value):
    assert _diagnosis([[_request("B", cost_usd=value)]]).excluded == frozenset()


def test_one_value_too_large_for_a_float_on_its_own_is_not_in_the_class():
    assert _diagnosis([[_request("B", cost_usd=10**400)]]).excluded == frozenset()
    assert _diagnosis([[_request("B", cost_usd=10**400), _request("B", cost_usd=0.5)]]
                      ).excluded == frozenset()
    assert _diagnosis([[_request("B", input_tokens=10**400), _request("B", input_tokens=0.5)]]
                      ).excluded == frozenset()


def test_costs_that_overflow_only_across_rows_of_one_session_fail_cost_usd_over_the_shown_rows():
    two_rows = [_request("B", agent="main", cost_usd=_BIG), _request("B", agent="x", cost_usd=_BIG)]
    assert _named(_diagnosis([two_rows])) == {"B": (("cost_usd",), False)}
    # Added in the order the report lists its rows, highest cost first, whatever the source order.
    reordered = [
        _request("B", agent="a", cost_usd=-_BIG),
        _request("B", agent="b", cost_usd=_BIG),
        _request("B", agent="c", cost_usd=_BIG),
    ]
    assert _named(_diagnosis([reordered])) == {"B": (("cost_usd",), False)}
    # Whole numbers whose total is too large for a float, across rows.
    integers = [
        _request("B", agent="a", cost_usd=10**308),
        _request("B", agent="b", cost_usd=10**308),
    ]
    assert _named(_diagnosis([integers])) == {"B": (("cost_usd",), False)}
    # A model failure in one row does not hide it.
    mixed = [_request("B", agent="a", cost_usd=_BIG, model="m"), _request("B", agent="a", model=7),
             _request("B", agent="b", cost_usd=_BIG)]
    assert _named(_diagnosis([mixed])) == {"B": (("cost_usd",), True)}


def test_only_the_shown_rows_are_added_for_cross_row_cost():
    rows = [_request("B", agent="main", cost_usd=_BIG), _request("B", agent="x", cost_usd=_BIG)]
    only_x = _diagnosis([rows], where=(("agent.name", "x"),))
    assert only_x.excluded == frozenset() and only_x.left_out == ()
    assert _named(_diagnosis([rows], where=(("session.id", "B"),))) == {"B": (("cost_usd",), False)}


def test_costs_of_different_sessions_are_never_added_to_decide_a_session():
    found = _diagnosis([[_request("A", cost_usd=_BIG), _request("B", cost_usd=_BIG)]])
    assert found.excluded == frozenset() and found.left_out == ()


@pytest.mark.parametrize("other", [7, 7.5, True, False])
def test_text_with_a_number_or_a_boolean_in_one_row_fails_models(other):
    found = _diagnosis([[_request("B", model="m"), _request("B", model=other)]])
    assert _named(found) == {"B": ((), True)}


@pytest.mark.parametrize(
    "models",
    [("m", "n"), (7, 8.5), (True, False), (7, True)],
    ids=["all text", "all numeric", "all boolean", "number and boolean"],
)
def test_all_text_all_numeric_or_all_boolean_models_in_one_row_do_not_fail(models):
    found = _diagnosis([[_request("B", model=model) for model in models]])
    assert found.excluded == frozenset()


def test_models_in_different_rows_never_compare():
    rows = [_request("B", agent="a", model="m"), _request("B", agent="b", model=7)]
    assert _diagnosis([rows]).excluded == frozenset()


def test_list_and_object_models_are_not_a_model_diagnosis():
    for odd in ({"stringValue": ["x"]}, {"stringValue": {"k": "v"}}):
        assert _diagnosis([[_request("B", model=odd)]]).excluded == frozenset()
        assert _diagnosis([[_request("B", model="m"), _request("B", model=odd)]]
                          ).excluded == frozenset()
        assert _diagnosis([[_request("B", model="m"), _request("B", model=odd),
                            _request("B", model=7)]]).excluded == frozenset()


def test_a_model_failure_and_a_figure_failure_are_both_reported():
    both = [_request("B", model="m", cost_usd=_BIG), _request("B", model=7, cost_usd=_BIG)]
    assert _named(_diagnosis([both])) == {"B": (("cost_usd",), True)}
    split = [
        _request("B", agent="a", input_tokens=_BIG), _request("B", agent="a", input_tokens=_BIG),
        _request("B", agent="b", cost_usd=_BIG), _request("B", agent="b", cost_usd=_BIG),
    ]
    assert _named(_diagnosis([split])) == {"B": (("input_tokens", "cost_usd"), False)}


def test_a_failing_row_the_where_does_not_show_still_diagnoses_its_session():
    entries = [[_request("A"), *_pair("C", cost_usd=_BIG), *_pair("D", model="m")[:1],
                _request("D", model=7)]]
    unselected = _diagnosis(entries, where=(("session.id", "A"),))
    assert unselected.excluded == {"C", "D"} and unselected.left_out == ()
    # A session is named when the filter selects any of its requests, a good row of it included.
    rows = [_request("B", agent="ok", cost_usd=0.25), *_pair("B", agent="bad", cost_usd=_BIG)]
    named = _diagnosis([rows], where=(("agent.name", "ok"),))
    assert named.excluded == {"B"} and _named(named) == {"B": (("cost_usd",), False)}


def test_the_prefix_does_not_change_which_sessions_are_diagnosed():
    split_models = [
        _request("B", model="m", **{"team.k": "1"}),
        _request("B", model=7, **{"team.k": "2"}),
    ]
    split_costs = [_request("C", cost_usd=_BIG, **{"team.k": "1"}),
                   _request("C", cost_usd=_BIG, **{"team.k": "2"})]
    for prefix in (None, "team"):
        found = _diagnosis([split_models, split_costs], prefix=prefix)
        assert _named(found) == {"B": ((), True), "C": (("cost_usd",), False)}


def test_the_missing_session_id_is_one_session_and_a_resource_only_id_is_not():
    records = _pair(_MISSING, cost_usd=_BIG)
    found = _stream_read._diagnose(
        [_log_line(*records, resource={"session.id": "R"})], prefix=None, where=())
    assert found.excluded == {None}
    assert [(item.session_id, item.figures_not_added_up) for item in found.left_out] == [
        (None, ("cost_usd",))]
    assert found.left_out[0].session_id is None  # an identity, never its text
    resource_wins = _diagnosis([_pair("B", cost_usd=_BIG), _pair(_MISSING, cost_usd=0.5)])
    assert resource_wins.excluded == {"B"}


def test_no_selected_requests_gives_no_diagnostic_values():
    entries = [_pair("B", cost_usd=_BIG)]
    nothing = _diagnosis(entries, where=(("session.id", "Z"),))
    assert nothing.excluded == {"B"} and nothing.left_out == ()
    empty = _stream_read._diagnose([], prefix=None, where=())
    assert empty.excluded == frozenset() and empty.left_out == ()


def test_a_line_the_parser_refuses_or_a_key_nothing_can_hash_adds_no_diagnosis():
    entries = ["garbage {", _UNHASHABLE_ATTRIBUTE_KEY, [_request("B")]]
    assert _diagnosis(entries).excluded == frozenset()
    unhashable = [_log_line({"event.name": "api_request", "session.id": ["l"], "cost_usd": 1.0})]
    assert _stream_read._diagnose(unhashable, prefix=None, where=()).excluded == frozenset()


# ── agents recovery, Task 4: `recover()` — diagnose, exclude, rebuild ────────────────────────────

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


@pytest.mark.parametrize(
    "entries",
    [
        [[_request("B", cost_usd=10**400)]],
        [[_request("A", cost_usd=_BIG), _request("B", cost_usd=_BIG)]],
        [[_request("B", model=_LIST_MODEL)], [_request("B", model="m")]],
        [[_request("B", model=7)]],
        [[_request("A", cost_usd=0.25)]],
        [],
    ],
    ids=["lone oversized", "overflow together", "list model", "numeric model", "finite", "empty"],
)
def test_recover_gives_nothing_when_no_session_is_in_class(tmp_path, entries):
    reader = _agents_stream(tmp_path, _stream_lines(entries))
    assert _recover(reader) is None


@pytest.mark.parametrize("options", _RECOVERY_OPTIONS, ids=str)
def test_recover_equals_the_stream_with_the_in_class_requests_removed(tmp_path, options):
    (tmp_path / "full").mkdir()
    (tmp_path / "removed").mkdir()
    full = _agents_stream(tmp_path / "full", _stream_lines(_RECOVERY_ENTRIES), _RECOVERY_METRICS)
    removed = _agents_stream(
        tmp_path / "removed",
        _stream_lines(_RECOVERY_ENTRIES, without={"B", "C", "D"}),
        _RECOVERY_METRICS,
    )
    strict = _stream_read._read_report(
        removed, **{"prefix": None, "where": (), "comparison": None, **options}
    )

    recovery = _recover(full, **options)

    assert repr(recovery.result) == repr(strict)
    selected = {"A": set(), "B": {"B"}}.get(dict(options.get("where", ())).get("session.id"))
    named = {found.session_id for found in recovery.left_out}
    assert named == ({"B", "C", "D"} if selected is None else selected)


def test_recover_excludes_an_unselected_in_class_session_without_naming_it(tmp_path):
    (tmp_path / "full").mkdir()
    (tmp_path / "removed").mkdir()
    entries = [[_request("A", cost_usd=0.25)], *_RECOVERY_ENTRIES[3:4]]
    where = (("session.id", "A"),)
    full = _agents_stream(tmp_path / "full", _stream_lines(entries))
    removed = _agents_stream(tmp_path / "removed", _stream_lines(entries, without={"D"}))

    recovery = _recover(full, where=where)

    assert recovery.left_out == ()
    strict = _stream_read._read_report(removed, prefix=None, where=where, comparison=None)
    assert repr(recovery.result) == repr(strict)


def test_recover_with_an_in_class_session_beside_an_independent_blocker_raises(tmp_path):
    # A model no set can hold fails where the rebuild folds it: recover() raises, no report.
    entries = [_pair("B", cost_usd=_BIG), [_request("X", model=_LIST_MODEL)]]
    reader = _agents_stream(tmp_path, _stream_lines(entries))
    with _attempt_over(reader) as attempt:
        with pytest.raises(TypeError):
            attempt.recover()


def test_recover_leaves_a_blocker_that_only_rendering_meets_to_the_render(tmp_path):
    # Costs of two sessions that overflow only together are met by the total the report prints, so
    # the rebuild hands the report over and printing it raises: a partly valid report is not made.
    together = [_request("P", cost_usd=_BIG), _request("Q", cost_usd=_BIG)]
    entries = [_pair("B", cost_usd=_BIG), together]
    reader = _agents_stream(tmp_path, _stream_lines(entries))
    recovery = _recover(reader)
    assert {found.session_id for found in recovery.left_out} == {"B"}
    with pytest.raises(OverflowError):
        _rendered(recovery.result.report)


def _metrics_paths():
    absent = FileNotFoundError(2, "No such file")
    denied = PermissionError(13, "Permission denied")
    return {
        "read": lambda: _FakePath(_FakeHandle([_metric_line(("A", 0.5)).encode() + b"\n"])),
        "absent": lambda: _FakePath(open_error=absent, stat_error=absent),
        "unopenable": lambda: _FakePath(open_error=denied),
        "uninspectable": lambda: _FakePath(open_error=denied, stat_error=denied),
    }


@pytest.mark.parametrize("kind", list(_metrics_paths()))
def test_recover_reuses_the_original_metrics_outcome(kind):
    metrics = _metrics_paths()[kind]()
    logs = _logs_path(_stream_lines([[_request("A", cost_usd=0.5)], _pair("B", cost_usd=_BIG)]))
    with _attempt_over(_fake_reader(logs, metrics)) as attempt:
        _outcome(attempt.original)
        recovery = attempt.recover()
        first = attempt.metrics()
        assert recovery.result.report.metrics_state is first.state
        assert attempt.metrics() is first
    assert metrics.opened == 1
    assert (recovery.result.report.metrics_check is not None) == (kind in {"read", "absent"})


def test_scratch_is_removed_when_recovery_raises_returns_or_finds_nothing(tmp_path, monkeypatch):
    made = _watch_scratch(monkeypatch)
    blocked = _agents_stream(
        tmp_path, _stream_lines([_pair("B", cost_usd=_BIG), [_request("X", model=_LIST_MODEL)]])
    )
    with pytest.raises(TypeError):
        _recover(blocked)
    assert not made[-1].exists()

    recoverable = _agents_stream(tmp_path, _stream_lines([_pair("B", cost_usd=_BIG)]))
    assert _recover(recoverable) is not None
    assert not made[-1].exists()

    finite = _agents_stream(tmp_path, _stream_lines([[_request("A", cost_usd=0.5)]]))
    assert _recover(finite) is None
    assert not made[-1].exists()
    assert len(made) == 3


def test_no_report_sized_state_outlives_the_context(tmp_path):
    import gc
    import weakref

    reader = _agents_stream(tmp_path, _stream_lines([[_request("A")], _pair("B", cost_usd=_BIG)]))
    with _attempt_over(reader) as attempt:
        _outcome(attempt.original)
        recovery = attempt.recover()
        fold = weakref.ref(attempt._logs.fold)
        metrics = weakref.ref(attempt.metrics())
    gc.collect()
    assert (attempt._reader, attempt._logs, attempt._metrics) == (None, None, None)
    assert fold() is None and metrics() is None
    assert recovery.result.report is not None  # what the caller was given is the caller's


def test_recover_after_a_failed_source_read_does_not_exist(tmp_path):
    cases = [
        _FakePath(open_error=PermissionError(13, "Permission denied")),
        _FakePath(_FakeHandle([b"{}\n"], read_error=OSError(errno.EIO, "io"))),
        _FakePath(_FakeHandle([b"{}\n"], close_error=OSError(errno.EIO, "closed"))),
    ]
    for path in cases:
        assert _recover(_fake_reader(path)) is None
    assert _recover(_default_reader(tmp_path / "nowhere")) is None


# ── check recovery, Task 1: the `for_check` diagnosis ────────────────────────────────────────────


def _check_diagnosis(entries):
    return _stream_read._diagnose(_stream_lines(entries), prefix=None, where=(), for_check=True)


def _check_recover(reader):
    """What `check_main` does after the original failed: the original, then `recover(for_check)`."""
    with _attempt_over(reader) as attempt:
        _outcome(attempt.original)
        return attempt.recover(for_check=True)


def _costs(session, *values, agent="a1"):
    return [_request(session, agent=agent, cost_usd=value) for value in values]


def test_check_diagnosis_excludes_a_session_whose_group_cost_overflows():
    found = _check_diagnosis([_pair("B", cost_usd=_BIG)])
    assert found.excluded == {"B"}
    assert _named(found) == {"B": (("cost_usd",), False)}


def test_check_diagnosis_excludes_the_whole_session_when_one_group_fails(tmp_path):
    # `x` is healthy; the session is excluded as a whole, so the report holds none of its requests.
    entries = [_pair("B", cost_usd=_BIG), [_request("B", agent="x")], [_request("A")]]
    found = _check_diagnosis(entries)
    assert found.excluded == {"B"}
    recovery = _check_recover(_agents_stream(tmp_path, _stream_lines(entries)))
    assert {row.session_id for row in recovery.result.report.rows} == {"A"}


def test_check_diagnosis_unions_figures_across_groups_of_one_session():
    entries = [
        [
            _request("B", agent="a1", input_tokens=_BIG),
            _request("B", agent="a1", input_tokens=_BIG),
        ],
        [_request("B", agent="x", duration_ms=_BIG), _request("B", agent="x", duration_ms=_BIG)],
    ]
    assert _named(_check_diagnosis(entries)) == {"B": (("input_tokens", "duration_ms"), False)}


def test_check_diagnosis_keeps_figure_names_in_summed_fields_order():
    entries = [
        [_request("B", agent="x", **{figure: _BIG}), _request("B", agent="x", **{figure: _BIG})]
        for figure in reversed(_FIGURES)
    ]
    assert _named(_check_diagnosis(entries)) == {"B": (_FIGURES, False)}


def test_check_diagnosis_catches_order_dependent_overflow():
    def named(*values):
        return _named(_check_diagnosis([_costs("B", *values)]))

    assert named(_BIG, _BIG, -_BIG) == {"B": (("cost_usd",), False)}
    assert named(_BIG, -_BIG, _BIG) == {}
    assert named(-_BIG, _BIG, _BIG) == {}


def test_check_diagnosis_catches_opposite_infinities_together():
    both = _check_diagnosis([_costs("B", math.inf, -math.inf)])
    assert _named(both) == {"B": (("cost_usd",), False)}
    for value in (math.inf, -math.inf, math.nan):
        assert _check_diagnosis([_costs("B", value)]).excluded == frozenset()


def test_check_diagnosis_catches_named_session_integer_cost_beyond_a_float():
    found = _check_diagnosis([_costs("B", 10**308, 10**308)])
    assert _named(found) == {"B": (("cost_usd",), False)}


def test_check_diagnosis_leaves_the_none_sessions_integer_cost_alone():
    none = _MISSING
    assert _check_diagnosis([_costs(none, 10**308, 10**308)]).excluded == frozenset()
    non_cost = [_request("B", input_tokens=10**308), _request("B", input_tokens=10**308)]
    assert _check_diagnosis([non_cost]).excluded == frozenset()


def test_check_diagnosis_does_not_add_costs_across_groups_or_sessions():
    groups = [_costs("C", _BIG, agent="a1"), _costs("C", _BIG, agent="x")]
    sessions = [_costs("P", _BIG), _costs("Q", _BIG)]
    assert _check_diagnosis([*groups, *sessions]).excluded == frozenset()
    beside = _check_diagnosis([*groups, *sessions, _pair("B", cost_usd=_BIG)])
    assert beside.excluded == {"B"}
    assert _named(beside) == {"B": (("cost_usd",), False)}


def test_agents_default_still_diagnoses_its_cross_group_cost():
    entries = [_costs("C", _BIG, agent="a1"), _costs("C", _BIG, agent="x")]
    plain = _stream_read._diagnose(_stream_lines(entries), prefix=None, where=())
    explicit = _stream_read._diagnose(
        _stream_lines(entries), prefix=None, where=(), for_check=False
    )
    assert _named(plain) == {"C": (("cost_usd",), False)}
    assert _named(explicit) == _named(plain)
    assert _stream_read._diagnose(
        _stream_lines(entries), prefix=None, where=(), for_check=True
    ).excluded == frozenset()


@pytest.mark.parametrize("other", [7, 7.5, True, False])
def test_check_diagnosis_flags_text_beside_non_text_models_in_one_group(other):
    entries = [[_request("B", model="m"), _request("B", model=other)]]
    assert _named(_check_diagnosis(entries)) == {"B": ((), True)}


def test_check_diagnosis_ignores_missing_and_list_models():
    missing = [[_request("B", model="m"), _request("B", model=_MISSING)]]
    assert _check_diagnosis(missing).excluded == frozenset()
    listed = [[_request("B", model="m"), _request("B", model=_LIST_MODEL)]]
    assert _check_diagnosis(listed).excluded == frozenset()


def test_check_diagnosis_does_not_compare_models_across_groups_or_among_non_text():
    split = [[_request("B", agent="a1", model="m")], [_request("B", agent="x", model=7)]]
    assert _check_diagnosis(split).excluded == frozenset()
    for models in (("m", "n"), (7, 7.5), (True, 7), (7, False)):
        entries = [[_request("B", model=model) for model in models]]
        assert _check_diagnosis(entries).excluded == frozenset(), models


def test_check_diagnosis_keeps_failed_figures_when_models_also_fail():
    both = [_request("B", model="m", cost_usd=_BIG), _request("B", model=7, cost_usd=_BIG)]
    assert _named(_check_diagnosis([both])) == {"B": (("cost_usd",), True)}


def test_check_diagnosis_names_the_missing_session_as_none():
    none = _MISSING
    figures = _check_diagnosis([_costs(none, _BIG, _BIG)])
    assert _named(figures) == {None: (("cost_usd",), False)}
    models = _check_diagnosis([[_request(none, model="m"), _request(none, model=7)]])
    assert _named(models) == {None: ((), True)}
    # A `session.id` on the resource only does not make a session of the request.
    resource = _stream_read._diagnose(
        _stream_lines([_pair(_MISSING, cost_usd=_BIG)], resource={"session.id": "B"}),
        prefix=None, where=(), for_check=True,
    )
    assert _named(resource) == {None: (("cost_usd",), False)}


@pytest.mark.parametrize("kind", ["figures", "models", "both"])
def test_check_recovery_equals_the_stream_with_the_diagnosed_sessions_requests_removed(
    tmp_path, kind
):
    bad = {
        "figures": _pair("B", cost_usd=_BIG),
        "models": [_request("B", model="m"), _request("B", model=7)],
        "both": [_request("B", model="m", cost_usd=_BIG), _request("B", model=7, cost_usd=_BIG)],
    }[kind]
    entries = [[_request("A", cost_usd=0.25)], bad, [_completed("B")], "garbage {", ""]
    metrics = [_metric_line(("A", 0.25), ("B", 0.5))]
    (tmp_path / "full").mkdir()
    (tmp_path / "removed").mkdir()
    full = _agents_stream(tmp_path / "full", _stream_lines(entries), metrics)
    removed = _agents_stream(tmp_path / "removed", _stream_lines(entries, without={"B"}), metrics)
    strict = _stream_read._read_report(removed, prefix=None, where=(), comparison=None)

    recovery = _check_recover(full)

    assert repr(recovery.result) == repr(strict)
    assert {found.session_id for found in recovery.left_out} == {"B"}
    assert recovery.result.report.skipped_lines == strict.report.skipped_lines


def test_check_recovery_reads_the_source_once_and_the_metrics_at_most_once(tmp_path):
    entries = [[_request("A")], _pair("B", cost_usd=_BIG)]
    logs = _stream_lines(entries)
    with _attempt_over(_default_reader(_stream_dir(tmp_path, logs))) as attempt:
        _outcome(attempt.original)
        assert attempt.recover(for_check=True) is not None
        assert list(attempt.replay()) == logs
    metrics = _FakePath(_FakeHandle([_metric_line(("A", 0.5)).encode() + b"\n"]))
    with _attempt_over(_fake_reader(_logs_path(logs), metrics)) as attempt:
        _outcome(attempt.original)
        recovery = attempt.recover(for_check=True)
        assert attempt.metrics() is attempt.metrics()
        assert list(attempt.replay()) == logs
    assert metrics.opened == 1
    assert recovery.result.report.metrics_state is stream_usage.ReadState.READ


def _stream_dir(tmp_path, logs):
    _write_stream(tmp_path, logs, None)
    return tmp_path


def test_check_recovery_gives_nothing_after_a_failed_source_read(tmp_path):
    cases = [
        _FakePath(open_error=PermissionError(13, "Permission denied")),
        _FakePath(_FakeHandle([b"{}\n"], read_error=OSError(errno.EIO, "io"))),
    ]
    for path in cases:
        with _attempt_over(_fake_reader(path)) as attempt:
            original = attempt.original()
            assert attempt.recover(for_check=True) is None
            assert attempt.original().state is original.state
            assert attempt.original().reason == original.reason
    assert _check_recover(_default_reader(tmp_path / "nowhere")) is None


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


def test_check_recovery_removes_its_scratch_on_return_no_diagnosis_and_every_raise(tmp_path):
    files = _RecordedScratchFiles()

    def reader(entries):
        _write_stream(tmp_path, _stream_lines(entries), None)
        return stream_usage.Reader(files=files, directory=tmp_path)

    blocked = reader([_pair("B", cost_usd=_BIG), [_request("X", model=_LIST_MODEL)]])
    with pytest.raises(TypeError):
        _check_recover(blocked)
    assert not files.made[-1].exists()

    recoverable = reader([_pair("B", cost_usd=_BIG)])
    assert _check_recover(recoverable) is not None
    assert not files.made[-1].exists()

    finite = reader([[_request("A", cost_usd=0.5)]])
    assert _check_recover(finite) is None
    assert not files.made[-1].exists()
    assert len(files.made) == 3


class _NoScratchFiles(stream_usage.Files):
    """A hand-written `Files` port whose scratch seam refuses, every read left as the real port's."""

    def temporary_directory(self):
        raise OSError(errno.ENOSPC, "no space")


def test_check_recovery_propagates_a_scratch_failure(tmp_path):
    _write_stream(tmp_path, _stream_lines([_pair("B", cost_usd=_BIG)]), None)
    reader = stream_usage.Reader(files=_NoScratchFiles(), directory=tmp_path)
    with pytest.raises(OSError) as raised:
        _check_recover(reader)
    assert raised.value.errno == errno.ENOSPC


# ── agents totals, Task 1: a comparison side finishes each of its six sums on its own ──

_MODES = ("strict", "text", "json")
_RECOVERING_MODES = ("text", "json")


def _side_over(*requests, value="x", prefix=None):
    """A `--compare` side that has been given `requests`, one record each, in order."""
    side = _stream_read._CompareSide()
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


def test_strict_mode_side_group_is_what_it_was():
    finite = _side_over(_request("s1"), _request("s2", cost_usd=0.25))
    expected = finite.group("x")
    assert finite.group("x", totals_mode="strict") == expected
    assert expected.totals.cost_usd == 0.75 and expected.run_count == 2
    for keyword in ({}, {"totals_mode": "strict"}):
        overflowing = _side_over(*_across_sessions("cost_usd", _BIG, _BIG))
        with pytest.raises(OverflowError):
            overflowing.group("x", **keyword)


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_a_cost_that_overflows_across_sessions_is_left_out_with_its_means(mode):
    group = _side_over(*_across_sessions("cost_usd", _BIG, _BIG)).group("x", totals_mode=mode)
    assert group.totals.cost_usd is None
    assert group.mean_per_run.cost_usd is None
    assert group.mean_cost_per_run is None
    assert (group.totals.input_tokens, group.mean_per_run.input_tokens) == (20, 10.0)
    assert (group.totals.output_tokens, group.mean_per_run.output_tokens) == (10, 5.0)
    assert (group.totals.cache_read_tokens, group.mean_per_run.cache_read_tokens) == (0, 0.0)
    assert (group.totals.duration_ms, group.mean_per_run.duration_ms) == (200, 100.0)
    assert type(group.totals.input_tokens) is int and type(group.mean_per_run.input_tokens) is float


@pytest.mark.parametrize("figure", _FIGURES)
def test_each_of_the_six_figures_fails_independently(figure):
    group = _side_over(*_across_sessions(figure, _BIG, _BIG)).group("x", totals_mode="json")
    assert _unavailable(group) == {figure}
    means = {name: getattr(group.mean_per_run, name) for name in _FIGURES}
    assert {name for name, mean in means.items() if mean is None} == {figure}
    assert (group.mean_cost_per_run is None) == (figure == "cost_usd")


def test_several_figures_failing_together_leave_the_others_available():
    requests = _across_sessions("input_tokens", _BIG, _BIG, cost_usd=_BIG)
    group = _side_over(*requests).group("x", totals_mode="json")
    assert _unavailable(group) == {"input_tokens", "cost_usd"}
    assert group.totals.output_tokens == 10 and group.totals.duration_ms == 200
    assert group.mean_cost_per_run is None


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_opposite_infinities_across_sessions_are_left_out(mode):
    side = _side_over(*_across_sessions("cost_usd", math.inf, -math.inf))
    group = side.group("x", totals_mode=mode)
    assert _unavailable(group) == {"cost_usd"} and group.mean_cost_per_run is None


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("nonfinite", [math.inf, -math.inf, math.nan], ids=repr)
def test_a_single_nonfinite_result_is_available(mode, nonfinite):
    alone = _side_over(_request("s1", cost_usd=nonfinite)).group("x", totals_mode=mode)
    summed = _side_over(*_across_sessions("cost_usd", nonfinite, 0.5)).group("x", totals_mode=mode)
    for group in (alone, summed):
        assert group.totals.cost_usd is not None and group.mean_cost_per_run is not None
        assert repr(group.totals.cost_usd) == repr(nonfinite)


@pytest.mark.parametrize("mode", _MODES)
def test_one_session_that_overflows_alone_still_raises(mode):
    side = _side_over(_request("s1", cost_usd=_BIG), _request("s1", cost_usd=_BIG))
    with pytest.raises(OverflowError):
        side.group("x", totals_mode=mode)


def test_a_none_session_counts_as_a_session():
    unnamed = _request(_MISSING, cost_usd=_BIG)
    beside_a_named_one = _side_over(unnamed, _request("s1", cost_usd=_BIG))
    assert beside_a_named_one.group("x", totals_mode="json").totals.cost_usd is None
    # Two requests that carry no session are one session, the identity `None`: nothing to recover.
    with pytest.raises(OverflowError):
        _side_over(unnamed, unnamed).group("x", totals_mode="json")


def test_text_mode_leaves_out_an_integer_cost_total_too_large_to_print():
    tall = 10**308
    requests = _across_sessions("cost_usd", tall, tall)
    in_text = _side_over(*requests).group("x", totals_mode="text")
    assert in_text.totals.cost_usd is None and in_text.mean_per_run.cost_usd is None
    assert in_text.mean_cost_per_run is None
    in_json = _side_over(*requests).group("x", totals_mode="json")
    assert in_json.totals.cost_usd == 2 * tall and type(in_json.totals.cost_usd) is int
    assert in_json.mean_cost_per_run == 1e308


def test_equal_compare_values_are_finalized_per_side():
    cost_fails = _side_over(*_across_sessions("cost_usd", _BIG, _BIG), value="x")
    input_fails = _side_over(*_across_sessions("input_tokens", _BIG, _BIG), value="x")
    first = cost_fails.group("x", totals_mode="json")
    second = input_fails.group("x", totals_mode="json")
    assert (_unavailable(first), _unavailable(second)) == ({"cost_usd"}, {"input_tokens"})
    assert first is not second and first.value == second.value == "x"


def test_mean_of_an_absent_total_is_absent():
    totals = stream_usage.CompareTotals(input_tokens=4, cost_usd=None)
    group = _stream_read._compare_group_of("x", 2, totals, {})
    assert group.mean_per_run.input_tokens == 2.0
    assert group.mean_per_run.cost_usd is None and group.mean_cost_per_run is None
    no_runs = _stream_read._compare_group_of("x", 0, stream_usage.CompareTotals(), {})
    assert no_runs.mean_cost_per_run == 0.0 and no_runs.mean_per_run.input_tokens == 0.0


def test_diff_and_ratio_need_both_costs():
    def group(cost):
        totals = stream_usage.CompareTotals(cost_usd=cost)
        return _stream_read._compare_group_of("x", 1, totals, {})

    def result(a, b):
        return _stream_read._compare_result_of("arm", "x", "y", a, b)

    for a, b in ((group(None), group(1.0)), (group(1.0), group(None)), (group(None), group(None))):
        assert (result(a, b).diff, result(a, b).ratio) == (None, None)
    assert (result(group(2.0), group(3.0)).diff, result(group(2.0), group(3.0)).ratio) == (1.0, 1.5)
    zero_mean = result(group(0.0), group(3.0))
    assert (zero_mean.diff, zero_mean.ratio) == (3.0, None)
    assert result(None, group(None)).diff is None


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_failure_computing_a_mean_from_available_totals_still_propagates(mode):
    side = _side_over(*_across_sessions("input_tokens", 10**400, 10**400))
    with pytest.raises(OverflowError):
        side.group("x", totals_mode=mode)
    with pytest.raises(OverflowError):
        _stream_read._compare_group_of("x", 1, stream_usage.CompareTotals(input_tokens=10**400), {})


# ── agents totals, Task 2: the attempt finishes and recovers in a mode ───────────────────────────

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


def test_original_with_no_mode_is_what_it_was(tmp_path):
    reader = _agents_stream(tmp_path, _REFERENCE_LINES, [_metric_line(("s1", 0.875))])
    with _attempt_over(reader, comparison=("session.id", "s1", "s2")) as attempt:
        no_mode = attempt.original()
        assert repr(attempt.original(totals_mode="strict")) == repr(no_mode)
    (tmp_path / "o").mkdir()
    overflowing = _agents_stream(tmp_path / "o", _stream_lines(_overflowing_sides()))
    with _attempt_over(overflowing, comparison=_SIDES) as attempt:
        with pytest.raises(OverflowError):
            attempt.original()
        with pytest.raises(OverflowError):
            attempt.original(totals_mode="strict")
    for entries in (_RECOVERY_ENTRIES, [[_request("A", cost_usd=0.25)]]):
        (tmp_path / f"r{len(entries)}").mkdir()
        reader = _agents_stream(tmp_path / f"r{len(entries)}", _stream_lines(entries))
        with _attempt_over(reader) as attempt:
            _outcome(attempt.original)
            first = attempt.recover()
            second = attempt.recover(totals_mode="strict")
        assert repr(first) == repr(second)


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_original_in_a_recovering_mode_finishes_on_an_overflowing_total(tmp_path, mode):
    reader = _agents_stream(tmp_path, _stream_lines(_overflowing_sides()))
    with _attempt_over(reader, comparison=_SIDES) as attempt:
        result = attempt.original(totals_mode=mode)
    x = _compare_a(result)
    assert x.totals.cost_usd is None and x.mean_cost_per_run is None
    assert x.totals.input_tokens == 20
    assert result.report.compare.diff is None and result.report.compare.ratio is None
    assert result.report.compare.b.totals.cost_usd == 0.25


def test_original_in_json_mode_keeps_an_integer_total_the_text_cannot_print(tmp_path):
    tall = 10**308
    lines = _stream_lines(
        [[_request("A", agent="x", cost_usd=tall)], [_request("B", agent="x", cost_usd=tall)]]
    )
    reader = _agents_stream(tmp_path, lines)
    with _attempt_over(reader, comparison=_SIDES) as attempt:
        assert _compare_a(attempt.original(totals_mode="json")).totals.cost_usd == 2 * tall
        assert _compare_a(attempt.original(totals_mode="text")).totals.cost_usd is None


def test_original_can_be_called_again_in_a_mode_after_a_strict_failure():
    logs = _logs_path(_stream_lines(_overflowing_sides()))
    metrics = _FakePath(_FakeHandle([_metric_line(("A", 0.5)).encode() + b"\n"]))
    with _attempt_over(_fake_reader(logs, metrics), comparison=_SIDES) as attempt:
        with pytest.raises(OverflowError):
            attempt.original()
        held = attempt.metrics()
        report = attempt.original(totals_mode="text").report
        assert attempt.metrics() is held
        assert report.metrics_state is held.state
        again = attempt.original(totals_mode="text")
        assert repr(again) == repr(attempt.original(totals_mode="text"))
    assert (logs.opened, metrics.opened) == (1, 1)
    assert report.compare.a.totals.cost_usd is None


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_a_mode_after_a_strict_failure_gives_what_a_first_call_in_it_gives(mode):
    # The plan: `original(totals_mode=...)` after a strict `original()` has failed, on the same
    # attempt, "gives the same report a first call would" — a first call on a fresh attempt.
    def attempt_over_the_stream():
        logs = _logs_path(_stream_lines(_overflowing_sides()))
        metrics = _FakePath(_FakeHandle([_metric_line(("A", 0.5)).encode() + b"\n"]))
        return _attempt_over(_fake_reader(logs, metrics), comparison=_SIDES)

    with attempt_over_the_stream() as attempt:
        first = attempt.original(totals_mode=mode)
    with attempt_over_the_stream() as attempt:
        with pytest.raises(OverflowError):
            attempt.original()
        after_failure = attempt.original(totals_mode=mode)
    assert repr(after_failure) == repr(first)
    assert after_failure.report.compare.a.totals.cost_usd is None


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_recover_in_a_mode_excludes_sessions_then_leaves_out_the_total(tmp_path, mode):
    entries = [*_overflowing_sides(), _pair("E", agent="z", cost_usd=_BIG)]
    reader = _agents_stream(tmp_path, _stream_lines(entries))
    with _attempt_over(reader, comparison=_SIDES) as attempt:
        _outcome(attempt.original)
        recovery = attempt.recover(totals_mode=mode)
    assert {found.session_id for found in recovery.left_out} == {"E"}
    assert {row.session_id for row in recovery.result.report.rows} == {"A", "B", "C"}
    assert _compare_a(recovery.result).totals.cost_usd is None
    assert recovery.result.report.compare.b.totals.cost_usd == 0.25


@pytest.mark.parametrize("mode", _MODES)
def test_recover_still_returns_none_when_no_session_is_excluded(tmp_path, mode):
    reader = _agents_stream(tmp_path, _stream_lines(_overflowing_sides()))
    with _attempt_over(reader, comparison=_SIDES) as attempt:
        _outcome(attempt.original)
        assert attempt.recover(totals_mode=mode) is None


def test_an_unknown_mode_is_refused(tmp_path):
    reader = _agents_stream(tmp_path, _stream_lines([[_request("A")]]))
    with _attempt_over(reader) as attempt:
        with pytest.raises(ValueError):
            attempt.original(totals_mode="yaml")
        with pytest.raises(ValueError):
            attempt.recover(totals_mode="yaml")


def test_a_mode_spelled_as_text_is_the_member_of_that_name():
    modes = _stream_read.TotalsMode
    assert [modes(text) for text in ("strict", "text", "json")] == list(modes)
    assert _stream_read._checked_mode("json") is modes.JSON
    assert _stream_read._checked_mode(modes.TEXT) is modes.TEXT
    with pytest.raises(ValueError, match="totals_mode must be one of"):
        _stream_read._checked_mode("yaml")


def test_check_recovery_is_untouched(tmp_path):
    reader = _agents_stream(tmp_path, _stream_lines(_RECOVERY_ENTRIES))
    with _attempt_over(reader) as attempt:
        _outcome(attempt.original)
        plain = attempt.recover(for_check=True)
        assert repr(attempt.recover(for_check=True, totals_mode="strict")) == repr(plain)
    assert plain is not None and {found.session_id for found in plain.left_out}


# ── command model policy, Task 1: the projection `agents` and `check` read through ───────────────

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


def test_the_default_attempt_is_unchanged(tmp_path):
    structured = _stream_in(tmp_path, "structured", [[_request("A", model=_STRUCTURED_LIST)]])
    with _attempt_over(structured) as attempt:
        assert _outcome(attempt.original)[:2] == ("raised", TypeError)
    scalar = _stream_in(tmp_path, "scalar", [[_request("A", model=7)]])
    with _attempt_over(scalar) as attempt:
        assert _models_by_session(attempt.original()) == {"A": (7,)}


def test_an_unknown_policy_is_refused(tmp_path):
    reader = _stream_in(tmp_path, "any", [[_request("A")]])
    for refused in ("agents", "AGENTS-TEXT", "", 7):
        with pytest.raises(ValueError, match="model_policy must be one of"):
            with _attempt_over(reader, model_policy=refused):
                pass
    policies = _stream_read._ModelPolicy
    assert [policy.value for policy in policies] == list(_MODEL_POLICIES)
    for accepted in (*_MODEL_POLICIES, *policies):
        with _attempt_over(reader, model_policy=accepted) as attempt:
            assert attempt.original().report is not None


def test_agents_json_view_drops_structured_models_and_keeps_text_and_scalars(tmp_path):
    entries = [
        [_request("A", model=_STRUCTURED_LIST), _request("B", model=_STRUCTURED_OBJECT)],
        [
            _request("C", model="m", cost_usd=0.1),
            _request("C", model=_STRUCTURED_LIST, cost_usd=0.1),
        ],
        [
            _request("D", model=7, cost_usd=0.2),
            _request("D", model=_STRUCTURED_OBJECT, cost_usd=0.2),
        ],
    ]
    edited = [
        [_request("A", model=_MISSING), _request("B", model=_MISSING)],
        [_request("C", model="m", cost_usd=0.1), _request("C", model=_MISSING, cost_usd=0.1)],
        [_request("D", model=7, cost_usd=0.2), _request("D", model=_MISSING, cost_usd=0.2)],
    ]
    projected = _original_in(tmp_path, "projected", entries, "agents-json")
    assert _models_by_session(projected) == {"A": (), "B": (), "C": ("m",), "D": (7,)}
    assert [row.request_count for row in projected.report.rows if row.session_id == "C"] == [2]
    assert repr(projected) == repr(_original_in(tmp_path, "edited", edited))


def test_agents_text_view_also_drops_scalar_models_on_selected_records(tmp_path):
    entries = [
        [_request("A", model=7), _request("B", model=True, cost_usd=0.25)],
        [_request("C", model=2.5, cost_usd=0.2), _request("E", model="m", cost_usd=0.1)],
        [_request("F", model=_STRUCTURED_LIST, cost_usd=0.05)],
    ]
    edited = [
        [_request("A", model=_MISSING), _request("B", model=_MISSING, cost_usd=0.25)],
        [_request("C", model=_MISSING, cost_usd=0.2), _request("E", model="m", cost_usd=0.1)],
        [_request("F", model=_MISSING, cost_usd=0.05)],
    ]
    projected = _original_in(tmp_path, "projected", entries, "agents-text")
    assert _models_by_session(projected) == {
        "A": (), "B": (), "C": (), "E": ("m",), "F": ()
    }
    assert repr(projected) == repr(_original_in(tmp_path, "edited", edited))
    kept = _original_in(tmp_path, "json", entries[:2], "agents-json")
    assert _models_by_session(kept) == {"A": (7,), "B": (True,), "C": (2.5,), "E": ("m",)}


def test_agents_text_view_keeps_scalar_models_on_records_the_where_does_not_select():
    projection = _stream_read._ModelProjection(
        "agents-text", where=(("session.id", "G"),), prefix=None
    )
    unselected = _record_of(_request("A", model=7))
    selected = _record_of(_request("G", model=7))
    assert projection(unselected) is unselected
    assert "model" not in projection(selected).record_attrs
    structured = _record_of(_request("A", model=_STRUCTURED_LIST))
    assert "model" not in projection(structured).record_attrs  # a structured model goes everywhere


def test_check_view_matches_the_json_view(tmp_path):
    entries = [
        [
            _request("A", model=_STRUCTURED_LIST),
            _request("G", model="m", cost_usd=0.25),
            _request("N", model=7, cost_usd=0.1),
        ]
    ]
    for name, options in (("whole", {}), ("filtered", {"where": (("session.id", "G"),)})):
        checked = _original_in(tmp_path, f"check-{name}", entries, "check", **options)
        as_json = _original_in(tmp_path, f"json-{name}", entries, "agents-json", **options)
        assert repr(checked) == repr(as_json)
        assert all(
            not isinstance(model, (list, dict))
            for row in checked.report.rows
            for model in row.models
        )
    whole = _original_in(tmp_path, "check-models", entries, "check")
    assert _models_by_session(whole) == {"A": (), "G": ("m",), "N": (7,)}


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_a_session_with_text_and_scalar_models_in_one_row_keeps_its_scalars_in_every_policy(
    tmp_path, policy
):
    with_structured = [
        [_request("A", model="m"), _request("A", model=7), _request("A", model=_STRUCTURED_LIST)]
    ]
    edited = [
        [_request("A", model="m"), _request("A", model=7), _request("A", model=_MISSING)]
    ]

    def recovered(name, entries, model_policy):
        reader = _stream_in(tmp_path, name, entries)
        options = {} if model_policy is None else {"model_policy": model_policy}
        with _attempt_over(reader, **options) as attempt:
            assert _outcome(attempt.original)[:2] == ("raised", TypeError)
            return attempt.recover(for_check=policy == "check")

    got = recovered("projected", with_structured, policy)
    expected = recovered("edited", edited, None)
    assert got is not None and expected is not None
    assert [(item.session_id, item.models_not_compared) for item in got.left_out] == [("A", True)]
    assert got.left_out == expected.left_out
    assert repr(got.result) == repr(expected.result)


def test_text_and_scalar_models_in_different_rows_are_not_the_exception(tmp_path):
    entries = [
        [
            _request("A", agent="a1", model="m", cost_usd=0.5),
            _request("A", agent="a2", model=7, cost_usd=0.25),
            _request("A", agent="a2", model=_STRUCTURED_LIST, cost_usd=0.25),
        ]
    ]
    reader = _stream_in(tmp_path, "text", entries)
    with _attempt_over(reader, model_policy="agents-text") as attempt:
        result = attempt.original()
        assert attempt.recover() is None  # nothing is left out
    assert {row.agent_name: row.models for row in result.report.rows} == {"a1": ("m",), "a2": ()}
    kept = _stream_in(tmp_path, "json", entries)
    with _attempt_over(kept, model_policy="agents-json") as attempt:
        rows = {row.agent_name: row.models for row in attempt.original().report.rows}
    assert rows == {"a1": ("m",), "a2": (7,)}


def test_the_exception_is_decided_on_the_unprefixed_row(tmp_path):
    entries = [
        [
            _request("A", model="m", **{"team.name": "alpha"}),
            _request("A", model=7, **{"team.name": "beta"}),
        ]
    ]

    def recovered(name, **options):
        reader = _stream_in(tmp_path, name, entries)
        with _attempt_over(reader, prefix="team", **options) as attempt:
            assert _outcome(attempt.original)[:2] == ("raised", TypeError)
            return attempt.recover()

    got = recovered("projected", model_policy="agents-text")
    expected = recovered("legacy")
    assert [item.session_id for item in got.left_out] == ["A"]
    assert repr(got) == repr(expected)


def test_the_projection_precedes_selection_and_comparison(tmp_path):
    entries = [[_request("A", model=7, cost_usd=0.5), _request("G", model="m", cost_usd=0.25)]]
    cases = {
        "agents-text": {"7": (), "m": ("G",)},
        "agents-json": {"7": ("A",), "m": ("G",)},
    }
    for policy, selected in cases.items():
        for model, sessions in selected.items():
            result = _original_in(
                tmp_path, f"{policy}-{model}", entries, policy, where=(("model", model),)
            )
            assert tuple(row.session_id for row in result.report.rows) == sessions
    compared = {}
    for policy in cases:
        result = _original_in(
            tmp_path, f"compare-{policy}", entries, policy, comparison=("model", "7", "m")
        )
        compare = result.report.compare
        compared[policy] = (compare.a is not None, compare.b.run_count)
    assert compared == {"agents-text": (False, 1), "agents-json": (True, 1)}


@pytest.mark.parametrize("options", [{}, {"where": (("session.id", "C"),)}], ids=str)
@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_the_projection_reaches_recovery_and_the_whole_session_rows(tmp_path, policy, options):
    entries = [_pair("B", cost_usd=_BIG), [_request("C", model=_STRUCTURED_LIST, cost_usd=0.25)]]
    edited = [_pair("B", cost_usd=_BIG), [_request("C", model=_MISSING, cost_usd=0.25)]]
    for_check = policy == "check"

    def recovered(name, stream, model_policy):
        reader = _stream_in(tmp_path, name, stream)
        extra = {} if model_policy is None else {"model_policy": model_policy}
        with _attempt_over(reader, **options, **extra) as attempt:
            assert _outcome(attempt.original)[:2] == ("raised", OverflowError)
            return attempt.recover(for_check=for_check)

    got = recovered("projected", entries, policy)
    expected = recovered("edited", edited, None)
    assert {item.session_id for item in got.left_out} == {
        item.session_id for item in expected.left_out
    }
    assert repr(got.result) == repr(expected.result)
    assert _models_by_session(got.result) == {"C": ()}


def test_nothing_is_mutated_and_other_records_are_untouched(tmp_path):
    projection = _stream_read._ModelProjection("agents-text", where=(), prefix=None)
    request = _record_of(
        _request("A", model=_STRUCTURED_LIST), resource={"model": ["resource"], "host": "h"}
    )
    before = (dict(request.record_attrs), request.resource_attrs, dict(request.resource_attrs))
    projected = projection(request)
    assert projected is not request and "model" not in projected.record_attrs
    assert projected.resource_attrs is request.resource_attrs
    after = (dict(request.record_attrs), request.resource_attrs, dict(request.resource_attrs))
    assert after == before
    assert {key: value for key, value in request.record_attrs.items() if key != "model"} == dict(
        projected.record_attrs
    )

    other = _record_of(_completed("A", model=_STRUCTURED_LIST), {"event.name": "other", "model": 7})
    assert projection(other) is other
    resource_only = _record_of(_request("A", model=_MISSING), resource={"model": 7})
    assert projection(resource_only) is resource_only

    lines = [
        _log_line(_request("A", model=_STRUCTURED_LIST)),
        "garbage {",
        _log_line(_completed("A")),
    ]
    reader = _agents_stream(tmp_path, lines)
    with _attempt_over(reader, model_policy="agents-text") as attempt:
        attempt.original()
        assert list(attempt.replay()) == lines


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_a_record_with_an_unhashable_row_key_fails_where_it_failed_before(tmp_path, policy):
    unhashable = {"stringValue": ["s"]}
    entries = [
        [_request("A", model=_STRUCTURED_LIST)],
        [_request(unhashable, model=_STRUCTURED_LIST)],
    ]
    lines = [_log_line(*entry) for entry in entries]  # `_stream_lines` would hash the key
    (tmp_path / "legacy").mkdir()
    (tmp_path / "projected").mkdir()
    with _attempt_over(_agents_stream(tmp_path / "legacy", lines)) as attempt:
        expected = _outcome(attempt.original)
    reader = _agents_stream(tmp_path / "projected", lines)
    with _attempt_over(reader, model_policy=policy) as attempt:
        assert _outcome(attempt.original) == expected
        assert attempt.recover(for_check=policy == "check") is None
    assert expected[:2] == ("raised", TypeError)
    projection = _stream_read._ModelProjection(policy, where=(), prefix=None)
    projected = projection(_record_of(_request(unhashable, model=_STRUCTURED_LIST)))
    assert "model" not in projected.record_attrs


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_an_unread_source_gives_its_state_and_no_report(tmp_path, policy):
    cases = {
        "open": (
            _FakePath(open_error=PermissionError(13, "Permission denied")),
            stream_usage.ReadState.UNOPENABLE,
            "Permission denied",
        ),
        "mid-read": (
            _FakePath(_FakeHandle([b"{}\n"], read_error=OSError(errno.EIO, "io"))),
            stream_usage.ReadState.UNOPENABLE,
            "io",
        ),
    }
    for name, (path, state, reason) in cases.items():
        with _attempt_over(_fake_reader(path), model_policy=policy) as attempt:
            result = attempt.original()
            assert attempt.recover(for_check=policy == "check") is None
        assert (result.state, result.report, result.reason) == (state, None, reason), name
    with _attempt_over(_default_reader(tmp_path / "nowhere"), model_policy=policy) as attempt:
        result = attempt.original()
    assert (result.state, result.report) == (stream_usage.ReadState.NOTHING_RECEIVED, None)


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_the_source_is_read_once_and_the_scratch_is_removed_on_every_exit(
    tmp_path, monkeypatch, policy
):
    made = _watch_scratch(monkeypatch)
    seen = []
    original = stream_usage.Files._fold_outcome

    def spy(self, path, new_fold):
        seen.append(getattr(path, "name", None))
        return original(self, path, new_fold)

    monkeypatch.setattr(stream_usage.Files, "_fold_outcome", spy)
    entries = [_pair("B", cost_usd=_BIG), [_request("C", model=_STRUCTURED_LIST)]]
    reader = _stream_in(tmp_path, "stream", entries)
    with _attempt_over(reader, model_policy=policy) as attempt:
        _outcome(attempt.original)
        _outcome(lambda: attempt.original(totals_mode="text"))
        _outcome(lambda: attempt.original(totals_mode="json"))
        assert attempt.recover(totals_mode="text") is not None
        assert attempt.recover(for_check=True, totals_mode="json") is not None
        assert made[-1].is_dir()
    assert seen == ["logs.jsonl", "metrics.jsonl"]
    assert not made[-1].exists()

    unread = _default_reader(tmp_path / "nowhere")
    with _attempt_over(unread, model_policy=policy) as attempt:
        assert attempt.original().report is None
    assert not made[-1].exists()

    with pytest.raises(RuntimeError, match="body"):
        with _attempt_over(reader, model_policy=policy):
            raise RuntimeError("body")
    assert not made[-1].exists()

    late = _FakePath(_FakeHandle([_log_line(_request("A")).encode() + b"\n"],
                                 read_error=OSError(errno.EIO, "io")))
    with _attempt_over(_fake_reader(late), model_policy=policy) as attempt:
        result = attempt.original()
    assert result.report is None and result.reason == "io"
    assert not made[-1].exists()


# ── command model policy, Task 2: the sessions whose models the report did not use ───────────────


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


@pytest.mark.parametrize("policy", ["agents-json", "check"])
def test_agents_json_names_a_session_for_a_structured_model_only(tmp_path, policy):
    entries = [
        [
            _request("A", model=7, cost_usd=0.1),
            _request("N", model=True, cost_usd=0.1),
            _request("B", model=_STRUCTURED_LIST, cost_usd=0.1),
            _request("C", model=_STRUCTURED_OBJECT, cost_usd=0.1),
            _request("T", model="m", cost_usd=0.1),
        ]
    ]
    assert _not_used(tmp_path, "any", entries, policy) == ("B", "C")


def test_agents_text_names_a_session_for_a_scalar_or_a_structured_model_on_a_selected_record(
    tmp_path,
):
    entries = [
        [
            _request("A", model=7, cost_usd=0.5),
            _request("A", model=_MISSING, cost_usd=0.25),
            _request("B", model=_STRUCTURED_LIST, cost_usd=0.5),
            _request("C", model=True, cost_usd=0.5),
            _request("T", model="m", cost_usd=0.5),
        ]
    ]
    assert _not_used(tmp_path, "all", entries, "agents-text") == ("A", "B", "C")
    cases = {
        (("cost_usd", "0.5"),): ("A", "B", "C"),
        (("cost_usd", "0.25"),): (),  # the 7 sits on a record the --where does not select
        (("session.id", "T"),): (),  # nor does the structured model, nor the boolean
        (("session.id", "A"),): ("A",),
    }
    for index, (where, expected) in enumerate(cases.items()):
        assert _not_used(tmp_path, f"where{index}", entries, "agents-text", where=where) == expected
    json_view = _not_used(tmp_path, "json", entries, "agents-json", where=(("session.id", "A"),))
    assert json_view == ()  # a scalar is used in the other forms


def test_a_where_on_the_removed_model_selects_nothing_and_names_nobody(tmp_path):
    """CP-805 and CP-809: the report is the one for the file with the unused models removed, so a
    `--where` on the model value selects no record whose model was removed. Such a session has no
    request the report counts, and it is not named."""
    entries = [
        [
            _request("A", model=7, cost_usd=0.5),
            _request("B", model=_STRUCTURED_LIST, cost_usd=0.5),
            _request("G", model="m", cost_usd=0.25),
        ]
    ]
    cases = [
        ("agents-text", "7", ()),
        ("agents-text", "['m']", ()),
        ("agents-json", "['m']", ()),
        ("agents-json", "7", ("A",)),  # a scalar is used in JSON, so the record stays selected
    ]
    for index, (policy, model, shown) in enumerate(cases):
        where = (("model", model),)
        assert _not_used(tmp_path, f"names{index}", entries, policy, where=where) == ()
        result = _original_in(tmp_path, f"rows{index}", entries, policy, where=where)
        assert tuple(row.session_id for row in result.report.rows) == shown


def test_check_names_a_session_for_a_structured_model_whatever_the_where(tmp_path):
    entries = [
        [_request("A", model=_STRUCTURED_LIST), _request("G", model="m", cost_usd=0.25)],
        [_request("N", model=7, cost_usd=0.25)],
    ]
    assert _not_used(tmp_path, "check", entries, "check") == ("A",)
    # `check` has no `--where`: the attempt is given none, and a stray one is not a scope for it.
    assert _not_used(tmp_path, "json", entries, "agents-json", where=(("session.id", "G"),)) == ()


def test_repeated_models_rows_and_records_give_one_identity(tmp_path):
    entries = [
        [
            _request("A", agent="a1", model=_STRUCTURED_LIST),
            _request("A", agent="a1", model=_STRUCTURED_LIST),
            _request("A", agent="a2", model=_STRUCTURED_OBJECT),
            _request("A", agent="a3", model={"stringValue": [1, 2]}),
            _request("A", agent="a3", model=7),
        ],
        [_request("A", agent="a1", model=_STRUCTURED_OBJECT)],
    ]
    for policy in _MODEL_POLICIES:
        assert _not_used(tmp_path, policy, entries, policy) == ("A",)


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_an_excluded_session_is_not_named(tmp_path, policy):
    entries = [
        _pair("B", model=_STRUCTURED_LIST, cost_usd=_BIG),
        [
            _request("E", model="m"),
            _request("E", model=7),
            _request("E", model=_STRUCTURED_LIST),
        ],
        [_request("C", model=_STRUCTURED_LIST, cost_usd=0.25)],
    ]
    assert _not_used(tmp_path, "mixed", entries, policy, recovering=True) == ("C",)


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_a_session_with_no_session_id_is_named_as_none(tmp_path, policy):
    entries = [[_request(_MISSING, model=_STRUCTURED_LIST)]]
    named = _not_used(tmp_path, "none", entries, policy)
    assert named == (None,) and named[0] is None and named != ("None",)


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_identities_are_ordered_by_printed_text_and_stay_native(tmp_path, policy):
    def named(name, *sessions):
        entries = [[_request(session, model=_STRUCTURED_LIST) for session in sessions]]
        return _not_used(tmp_path, name, entries, policy)

    # A report cannot hold a number and a text session together (the metrics check sorts them), so
    # the native identities are tried in streams of one kind each.
    numbers = named("numbers", 2, 10, 3)
    assert numbers == (10, 2, 3) and {type(identity) for identity in numbers} == {int}
    texts = named("texts", "B", None, "A", "10", "2")
    assert texts == ("10", "2", "A", "B", None) and texts[-1] is None
    assert named("none-first", None, "None") == (None, "None")  # equal text: arrival order
    assert named("text-first", "None", None) == ("None", None)


def test_the_tuple_follows_the_report_last_produced(tmp_path):
    listed = _STRUCTURED_LIST
    requests = [[_request("A", model=listed), _request("C", model=listed)]]
    reader = _stream_in(tmp_path, "succeeds", requests)
    with _attempt_over(reader, model_policy="agents-json") as attempt:
        assert attempt.models_not_used == ()  # nothing has been read
        attempt.original()
        assert attempt.models_not_used == ("A", "C")
    assert attempt.models_not_used == ()  # closed

    excluded = [_pair("B", model=listed, cost_usd=_BIG), [_request("A", model=listed)]]
    reader = _stream_in(tmp_path, "excludes", excluded)
    with _attempt_over(reader, model_policy="agents-json") as attempt:
        assert _outcome(attempt.original)[:2] == ("raised", OverflowError)
        assert attempt.models_not_used == ()  # no report was produced
        assert attempt.recover() is not None
        assert attempt.models_not_used == ("A",)
    assert attempt.models_not_used == ()

    together = [
        [_request("A", agent="x", cost_usd=_BIG, model=listed)],
        [_request("B", agent="x", cost_usd=_BIG, model=listed)],
        [_request("C", agent="y", cost_usd=0.25, model=listed)],
    ]
    reader = _stream_in(tmp_path, "nothing-to-exclude", together)
    with _attempt_over(reader, model_policy="agents-json", comparison=_SIDES) as attempt:
        assert _outcome(attempt.original)[:2] == ("raised", OverflowError)
        assert attempt.recover(totals_mode="json") is None
        assert attempt.models_not_used == ()
        assert attempt.original(totals_mode="json").report is not None
        assert attempt.models_not_used == ("A", "B", "C")

    with _attempt_over(_default_reader(tmp_path / "nowhere"), model_policy="check") as attempt:
        assert attempt.original().report is None
        assert attempt.models_not_used == ()


def test_nothing_is_named_without_a_policy(tmp_path):
    reader = _stream_in(tmp_path, "legacy", [[_request("A", model=7)]])
    with _attempt_over(reader) as attempt:
        attempt.original()
        assert attempt.models_not_used == ()


def test_no_raw_model_value_is_in_the_identities(tmp_path):
    secret = "claude-secret-model"
    entries = [
        [
            _request("A", model={"stringValue": [secret]}),
            _request("B", model={"stringValue": {"n": secret}}),
            _request("C", model=7),
        ]
    ]
    for policy in _MODEL_POLICIES:
        named = _not_used(tmp_path, policy, entries, policy)
        assert named in {("A", "B"), ("A", "B", "C")}
        assert secret not in repr(named) and all(isinstance(item, str) for item in named)


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_the_evidence_does_not_grow_with_the_record_count(tmp_path, policy):
    import tracemalloc

    line = _log_line(
        _request("s1", model=_STRUCTURED_LIST, cost_usd=0.5),
        _request("s1", agent="a2", model=7),
        _request("s2", agent="a3", model="m"),
    )

    def peak(count):
        _write_stream(tmp_path, [line] * count)
        tracemalloc.start()
        try:
            with _attempt_over(_default_reader(tmp_path), model_policy=policy) as attempt:
                attempt.original()
                assert attempt.models_not_used == ("s1",)
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    small, large = peak(2_000), peak(20_000)
    assert large <= 1.5 * small, (small, large)


# ── row-key edit, Task 1: the edited-record view `agents` and `check` read through ───────────

_ROW_KEYS = ("session.id", "workflow.run_id", "query_source", "agent.name")
_VALUE_ENVELOPES = ("stringValue", "intValue", "doubleValue", "boolValue")
_ROW_KEY_LIST = {"stringValue": ["s"]}
_ROW_KEY_OBJECT = {"stringValue": {"n": "s"}}
# Session B at 1e308 twice, one request without an `agent.name`: one row once the other loses its
# structured one, and a total that cannot be added up.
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


@pytest.mark.parametrize("key", _ROW_KEYS)
@pytest.mark.parametrize("envelope", _VALUE_ENVELOPES)
@pytest.mark.parametrize("value", _STRUCTURED_ROW_VALUES)
def test_row_key_projection_removes_a_list_or_object_value_of_each_row_key(key, envelope, value):
    record = _record_of(_request("A", **{key: {envelope: value}}))
    assert key in record.record_attrs
    projected = _stream_read._RowKeyProjection()(record)
    assert key not in projected.record_attrs


@pytest.mark.parametrize("key", _ROW_KEYS)
@pytest.mark.parametrize(
    "held",
    [
        {"stringValue": "s"},
        {"intValue": 7},
        {"intValue": "7"},
        {"doubleValue": 1.5},
        {"boolValue": True},
        {"boolValue": False},
        {"stringValue": None},
        {},
        _MISSING,
    ],
)
def test_row_key_projection_keeps_values_that_are_not_structured(key, held):
    record = _record_of(_request("A", **{key: held}))
    projected = _stream_read._RowKeyProjection()(record)
    assert projected is record
    assert projected.record_attrs == record.record_attrs


def test_row_key_projection_leaves_other_events_alone():
    projection = _stream_read._RowKeyProjection()
    structured = {key: _ROW_KEY_LIST for key in _ROW_KEYS}
    for fields in (structured, {**structured, "model": "m"}):
        completed = _record_of(_completed("A", **fields))
        assert projection(completed) is completed
    unnamed = _record_of({"session.id": _ROW_KEY_LIST, "agent.name": _ROW_KEY_OBJECT})
    assert projection(unnamed) is unnamed
    other = _record_of(_completed("A", **{"event.name": "other", **structured}))
    assert projection(other) is other


def test_row_key_projection_does_not_mutate_what_it_was_given(tmp_path):
    projection = _stream_read._RowKeyProjection()
    request = _record_of(
        _request(_ROW_KEY_LIST, agent=_ROW_KEY_OBJECT),
        resource={"session.id": _ROW_KEY_LIST, "agent.name": _ROW_KEY_OBJECT},
    )
    before = (dict(request.record_attrs), dict(request.resource_attrs))
    projected = projection(request)
    assert (dict(request.record_attrs), dict(request.resource_attrs)) == before
    assert projected is not request
    assert projected.record_attrs is not request.record_attrs
    assert projected.resource_attrs is request.resource_attrs
    assert projected.resource_attrs["session.id"] == ["s"]  # a resource attribute is no row key

    lines = [
        _log_line(_request(_ROW_KEY_LIST, agent=_ROW_KEY_OBJECT)),
        "garbage {",
        _log_line(_completed("A")),
    ]
    reader = _agents_stream(tmp_path, lines)
    with _attempt_over(reader, omit_structured_row_keys=True) as attempt:
        attempt.original()
        assert list(attempt.replay()) == lines


def test_row_key_projection_removes_only_the_row_keys():
    record = _record_of(
        _request(
            _ROW_KEY_LIST,
            run=_ROW_KEY_OBJECT,
            model="m",
            cost_usd=0.5,
            **{"team.a": _ROW_KEY_LIST, "team.b": "t"},
        )
    )
    projected = _stream_read._RowKeyProjection()(record)
    removed = {"session.id", "workflow.run_id"}
    assert projected.record_attrs == {
        key: value for key, value in record.record_attrs.items() if key not in removed
    }
    assert projected.record_attrs["team.a"] == ["s"]  # a structured prefix label is no row key
    assert projected.record_attrs["cost_usd"] == 0.5 and projected.record_attrs["model"] == "m"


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


@pytest.mark.parametrize("policy", [None, *_MODEL_POLICIES])
@pytest.mark.parametrize("options", _ROW_KEY_OPTION_SETS)
def test_opt_in_original_report_equals_the_report_of_the_edited_stream(
    tmp_path, policy, options
):
    expected = _assert_reads_the_edited_stream(tmp_path, _ROW_KEY_ENTRIES, policy, **options)
    assert expected[0].startswith("('value'")  # the edited stream finishes; so must the opt-in


@pytest.mark.parametrize("policy", [None, *_MODEL_POLICIES])
def test_opt_in_original_report_merges_a_missing_key_row_and_reads_a_metrics_file(
    tmp_path, policy
):
    entries = [
        [_request("A", agent=_ROW_KEY_LIST, cost_usd=0.25)],
        [_request("A", agent=_MISSING, cost_usd=0.5)],
        [_request("B", cost_usd=0.5)],
    ]
    metrics = [_metric_line(("A", 0.75), ("B", 0.5))]
    _assert_reads_the_edited_stream(tmp_path, entries, policy, metrics=metrics)
    reader = _row_key_reader(tmp_path, "merged", entries, metrics)
    with _attempt_over(reader, **_row_key_options(policy, True)) as attempt:
        report = attempt.original().report
    merged = [row for row in report.rows if row.session_id == "A"]
    assert [(row.agent_name, row.request_count, row.cost_usd) for row in merged] == [
        (None, 2, 0.75)
    ]
    assert [check.session_id for check in report.metrics_check] == ["A", "B"]


def test_opt_in_without_a_model_policy_reads_the_edited_stream(tmp_path):
    entries = [
        [_request(_ROW_KEY_LIST, cost_usd=0.5), _request(_MISSING, cost_usd=0.25)],
        [_request("A", run=_ROW_KEY_OBJECT, source=_ROW_KEY_LIST, agent=_ROW_KEY_LIST)],
    ]
    expected = _assert_reads_the_edited_stream(tmp_path, entries, None)
    assert expected[0].startswith("('value'")
    with _attempt_over(_row_key_reader(tmp_path, "off", entries)) as attempt:
        assert _outcome(attempt.original)[:2] == ("raised", TypeError)  # the default is unchanged


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_opt_in_groups_models_after_the_row_key_is_removed(tmp_path, policy):
    entries = [
        [
            _request(_ROW_KEY_LIST, model="m", cost_usd=0.5),
            _request(_MISSING, model=7, cost_usd=0.25),  # one row with the one above, once edited
        ],
        [_request(_ROW_KEY_OBJECT, model=_STRUCTURED_LIST, agent="y", cost_usd=0.125)],
    ]
    expected = _assert_reads_the_edited_stream(tmp_path, entries, policy)
    edited = _row_key_reader(tmp_path, "check-edited", _without_structured_row_keys(entries))
    with _attempt_over(edited, **_row_key_options(policy, False)) as attempt:
        recovery = attempt.recover(for_check=policy == "check")
    assert recovery is not None
    assert [(item.session_id, item.models_not_compared) for item in recovery.left_out] == [
        (None, True)
    ]  # the edited stream leaves the merged session out by the model rule: so does the opt-in
    assert expected[3].startswith("('value'")


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_opt_in_model_notice_names_the_effective_session(tmp_path, policy):
    entries = [[_request(_ROW_KEY_LIST, model=_STRUCTURED_LIST, cost_usd=0.5)]]
    expected = _assert_reads_the_edited_stream(tmp_path, entries, policy)
    assert expected[-1] == (None,)


@pytest.mark.parametrize("policy", [None, *_MODEL_POLICIES])
@pytest.mark.parametrize("for_check", [False, True])
def test_opt_in_recovery_equals_the_recovery_of_the_edited_stream(tmp_path, policy, for_check):
    entries = [
        [_request("A", agent=_ROW_KEY_LIST, cost_usd=0.5)],
        _OVERFLOWING_B,
        [_request(_ROW_KEY_LIST, source=_ROW_KEY_OBJECT, cost_usd=0.25)],
    ]
    opted = _row_key_reader(tmp_path, "opted", entries)
    edited = _row_key_reader(tmp_path, "edited", _without_structured_row_keys(entries))
    expected = _observed(edited, policy, False, for_check=for_check)
    assert _observed(opted, policy, True, for_check=for_check) == expected
    if not for_check:  # the stream is not vacuous: `agents` cannot add B up, so it leaves B out
        with _attempt_over(edited, **_row_key_options(policy, False)) as attempt:
            recovery = attempt.recover()
        assert [item.session_id for item in recovery.left_out] == ["B"]


@pytest.mark.parametrize("policy", [None, *_MODEL_POLICIES])
def test_opt_in_report_is_the_same_on_a_repeat_call_and_in_another_mode(tmp_path, policy):
    entries = [
        _OVERFLOWING_B,
        [_request("A", run=_ROW_KEY_OBJECT, cost_usd=0.5)],
    ]
    expected = _assert_reads_the_edited_stream(tmp_path, entries, policy)
    reader = _row_key_reader(tmp_path, "twice", entries)
    with _attempt_over(reader, **_row_key_options(policy, True)) as attempt:
        first = repr(_outcome(attempt.original))
        assert repr(_outcome(attempt.original)) == first == expected[0]
        in_json = repr(_outcome(lambda: attempt.original(totals_mode="json")))
        assert in_json == expected[2]


# ── row-key edit, Task 2: what was removed, and the keys a report did not use ─────────────────

_FIXED_ORDER = ("session.id", "workflow.run_id", "query_source", "agent.name")


def _keys_of(tmp_path, name, entries, *, policy="agents-text", left_out=frozenset(), **options):
    """The keys the attempt names after its report: the first one, or the rebuilt one when the
    stream's first report fails."""
    reader = _row_key_reader(tmp_path, name, entries)
    with _attempt_over(reader, **_row_key_options(policy, True, **options)) as attempt:
        if _outcome(attempt.original)[0] == "raised":
            assert attempt.recover() is not None
        return attempt.row_keys_not_used(left_out)


def test_row_keys_not_used_names_each_removed_key_once_in_the_fixed_order(tmp_path):
    entries = [
        [_request("A", agent=_ROW_KEY_LIST)],
        [_request("B", source=_ROW_KEY_OBJECT)],
        [_request("C", run=_ROW_KEY_LIST)],
        [_request(_ROW_KEY_OBJECT)],
        [_request("A", agent=_ROW_KEY_OBJECT)] * 5,  # one key removed from many records
    ]
    assert _keys_of(tmp_path, "reversed", entries) == _FIXED_ORDER
    several = [[_request("A", agent=_ROW_KEY_LIST, source=_ROW_KEY_LIST, run=_ROW_KEY_LIST)]]
    assert _keys_of(tmp_path, "several", several) == _FIXED_ORDER[1:]
    one = [[_request(_ROW_KEY_LIST, agent=_ROW_KEY_LIST)]]
    assert _keys_of(tmp_path, "two", one) == ("session.id", "agent.name")
    assert isinstance(_keys_of(tmp_path, "type", one), tuple)


def test_row_keys_not_used_is_empty_when_nothing_was_removed(tmp_path):
    structured = {key: _ROW_KEY_LIST for key in _ROW_KEYS if key != "session.id"}
    entries = [
        [_request("A", run=7, source=True, agent=2.5)],
        [_request("B", run={"stringValue": None}, source=_MISSING, agent="x")],
        [_request("C", run={}, source={"intValue": "7"})],
    ]
    assert _keys_of(tmp_path, "scalars", entries) == ()
    resource = [[_request("A")]]
    reader = _row_key_reader(tmp_path, "resource", resource)
    (tmp_path / "resource" / "logs.jsonl").write_text(
        _log_line(_request("A"), resource={key: _ROW_KEY_LIST for key in _ROW_KEYS}) + "\n"
    )
    with _attempt_over(reader, **_row_key_options("agents-text", True)) as attempt:
        attempt.original()
        assert attempt.row_keys_not_used() == ()
    other_event = [[_request("A"), _completed("A", **structured)]]
    assert _keys_of(tmp_path, "event", other_event) == ()


@pytest.mark.parametrize("policy", [None, *_MODEL_POLICIES])
def test_row_keys_not_used_is_empty_with_the_option_off(tmp_path, policy):
    entries = [[_request("A", agent=_ROW_KEY_LIST)]]
    reader = _row_key_reader(tmp_path, "off", entries)
    with _attempt_over(reader, **_row_key_options(policy, False)) as attempt:
        assert _outcome(attempt.original)[:2] == ("raised", TypeError)
        assert attempt.row_keys_not_used() == ()
    plain = _row_key_reader(tmp_path, "plain", [[_request("A")]])
    with _attempt_over(plain, **_row_key_options(policy, False)) as attempt:
        attempt.original()
        assert attempt.row_keys_not_used() == ()


def test_row_keys_not_used_is_empty_before_a_report_after_close_and_on_an_unread_source(tmp_path):
    entries = [[_request("A", agent=_ROW_KEY_LIST)]]
    reader = _row_key_reader(tmp_path, "before", entries)
    with _attempt_over(reader, **_row_key_options("check", True)) as attempt:
        assert attempt.row_keys_not_used() == ()
        attempt.original()
        named = attempt.row_keys_not_used()
        assert named == ("agent.name",)
    assert attempt.row_keys_not_used() == ()  # closed: nothing report-sized outlives the attempt
    assert named == ("agent.name",)  # what was handed out stays valid

    missing = _default_reader(tmp_path / "nowhere")
    with _attempt_over(missing, omit_structured_row_keys=True) as attempt:
        assert attempt.original().report is None
        assert attempt.row_keys_not_used() == ()
    lines = (_log_line(_request("A", agent=_ROW_KEY_LIST)).encode() + b"\n",)
    midway = _FakePath(_FakeHandle(lines, read_error=OSError(errno.EIO, "io")))
    with _attempt_over(_fake_reader(midway), omit_structured_row_keys=True) as attempt:
        assert attempt.original().report is None  # read part-way, then failed
        assert attempt.row_keys_not_used() == ()


def test_a_removed_session_id_is_evidence_of_the_missing_identity(tmp_path):
    entries = [[_request(_ROW_KEY_LIST)], [_request("A")]]
    assert _keys_of(tmp_path, "none", entries) == ("session.id",)
    assert _keys_of(tmp_path, "a", entries, left_out=frozenset({"A"})) == ("session.id",)
    assert _keys_of(tmp_path, "gone", entries, left_out=frozenset({None})) == ()


def test_a_key_removed_only_from_left_out_sessions_is_not_named(tmp_path):
    entries = [[_request("B", agent=_ROW_KEY_LIST)], [_request("A")]]
    assert _keys_of(tmp_path, "all", entries) == ("agent.name",)
    assert _keys_of(tmp_path, "left", entries, left_out=frozenset({"B"})) == ()


def test_a_key_removed_from_a_left_out_and_a_retained_session_stays_named(tmp_path):
    entries = [[_request("B", agent=_ROW_KEY_LIST)], [_request("C", agent=_ROW_KEY_OBJECT)]]
    assert _keys_of(tmp_path, "both", entries, left_out=frozenset({"B"})) == ("agent.name",)
    mixed = [
        [_request("B", agent=_ROW_KEY_LIST, source=_ROW_KEY_LIST)],
        [_request("C", agent=_ROW_KEY_LIST)],
    ]
    assert _keys_of(tmp_path, "mixed", mixed, left_out=frozenset({"B"})) == ("agent.name",)


def test_a_session_excluded_internally_but_not_named_still_counts(tmp_path):
    entries = [
        _OVERFLOWING_B,
        [_request("A")],
    ]
    reader = _row_key_reader(tmp_path, "unselected", entries)
    options = _row_key_options("agents-text", True, where=(("session.id", "A"),))
    with _attempt_over(reader, **options) as attempt:
        assert _outcome(attempt.original)[0] == "raised"
        recovery = attempt.recover()
        assert recovery is not None and recovery.left_out == ()  # B is left out, and not named
        named = frozenset(item.session_id for item in recovery.left_out)
        assert attempt.row_keys_not_used(named) == ("agent.name",)
    whole = _row_key_reader(tmp_path, "whole", entries)
    with _attempt_over(whole, **_row_key_options("agents-text", True)) as attempt:
        assert _outcome(attempt.original)[0] == "raised"  # nothing filtered: B is named
        recovery = attempt.recover()
        named = frozenset(item.session_id for item in recovery.left_out)
        assert named == {"B"} and attempt.row_keys_not_used(named) == ()


@pytest.mark.parametrize(
    "options",
    [
        {"where": (("session.id", "nobody"),)},
        {"where": (("agent.name", "x"),)},
        {"prefix": "team"},
        {"comparison": ("agent.name", "x", "y")},
    ],
)
def test_evidence_ignores_where_prefix_and_compare(tmp_path, options):
    entries = [
        [_request("A", agent=_ROW_KEY_LIST, **{"team.n": "t"}), _request("G", agent="x")],
        [_request("C", source=_ROW_KEY_OBJECT, agent="y")],
    ]
    plain = _keys_of(tmp_path, "plain", entries)
    assert plain == ("query_source", "agent.name")
    assert _keys_of(tmp_path, "filtered", entries, **options) == plain


def test_evidence_after_recovery_comes_from_the_rebuilt_report(tmp_path):
    entries = [
        _OVERFLOWING_B,
        [_request("A", source=_ROW_KEY_LIST)],
    ]
    reader = _row_key_reader(tmp_path, "rebuilt", entries)
    with _attempt_over(reader, **_row_key_options("agents-text", True)) as attempt:
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.row_keys_not_used() == ()  # no report yet: nothing may be named
        recovery = attempt.recover()
        named = frozenset(item.session_id for item in recovery.left_out)
        assert named == {"B"}
        assert attempt.row_keys_not_used(named) == ("query_source",)
        assert attempt.row_keys_not_used() == ("query_source", "agent.name")


def test_a_second_report_in_another_mode_names_the_same_keys(tmp_path):
    entries = [
        [_request("A", agent=_ROW_KEY_LIST)],
        [_request(_ROW_KEY_LIST, source=_ROW_KEY_OBJECT)],
    ]
    reader = _row_key_reader(tmp_path, "modes", entries)
    expected = ("session.id", "query_source", "agent.name")
    with _attempt_over(reader, **_row_key_options("agents-json", True)) as attempt:
        attempt.original()
        assert attempt.row_keys_not_used() == expected
        attempt.original(totals_mode="json")
        attempt.original(totals_mode="text")
        assert attempt.recover() is None
        assert attempt.row_keys_not_used() == expected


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


def test_the_source_is_read_once_and_scratch_is_removed_with_the_option_on():
    logs = [_log_line(*_OVERFLOWING_B)]
    unread = stream_usage.ReadOutcome(state=stream_usage.ReadState.NOTHING_RECEIVED)
    port = _TrackedScratchPort(**{"logs.jsonl": _read(logs), "metrics.jsonl": unread})
    with _attempt_over(_reader_over(port), **_row_key_options("check", True)) as attempt:
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.recover(for_check=True) is not None
        _outcome(lambda: attempt.original(totals_mode="json"))
        attempt.row_keys_not_used()
        assert all(path.exists() for path in port.scratch_paths)
    assert port.calls == ["logs.jsonl", "metrics.jsonl"]
    assert port.scratch_allocations == 1 and not any(p.exists() for p in port.scratch_paths)
    with pytest.raises(RuntimeError):
        with _attempt_over(_reader_over(port), **_row_key_options("check", True)) as attempt:
            _outcome(attempt.original)
            raise RuntimeError("after the report")
    assert port.scratch_allocations == 2 and not any(p.exists() for p in port.scratch_paths)


def test_the_returned_tuple_is_a_copy(tmp_path):
    reader = _row_key_reader(tmp_path, "copy", [[_request("A", agent=_ROW_KEY_LIST)]])
    with _attempt_over(reader, **_row_key_options("agents-text", True)) as attempt:
        attempt.original()
        first = attempt.row_keys_not_used()
        assert first == ("agent.name",)
        assert attempt.row_keys_not_used() == first
        kept = attempt.row_keys_not_used(frozenset({"A"}))
        assert kept == () and attempt.row_keys_not_used() == first
    assert first == ("agent.name",) and attempt.row_keys_not_used() == ()


# ── structured group keys, Task 1: the opt-in edit, its snapshots and the label place ────────────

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


def test_the_option_off_reads_a_structured_label_as_it_always_did(tmp_path):
    lines = [_log_line(_request("A", **{"team.a": _LABEL_LIST}))]
    for off in ({}, {"omit_structured_group_keys": False}):
        reader = _group_reader(tmp_path, lines)
        with _attempt_over(reader, prefix="team", omit_structured_row_keys=True, **off) as attempt:
            assert _outcome(attempt.original)[:2] == ("raised", TypeError)
            assert attempt.labels_not_used() == ()


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_structured_label_on_the_record_is_read_as_absent(tmp_path, policy, held):
    lines = _group_lines(
        [[_request("A", cost_usd=0.5, **{"team.a": held}), _request("A", cost_usd=0.25)]]
    )
    report, labels = _read_labels(tmp_path, lines, policy=policy, prefix="team")
    row = _single_row(report)
    assert (row.request_count, row.cost_usd, row.labels) == (2, 0.75, {})
    assert labels == ("team.a",)


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_structured_label_on_the_resource_only_is_read_as_absent(tmp_path, policy, held):
    lines = [
        _log_line(_request("A", cost_usd=0.5), _request("A", cost_usd=0.25), resource={"team.a": held})
    ]
    report, labels = _read_labels(tmp_path, lines, policy=policy, prefix="team")
    row = _single_row(report)
    assert (row.request_count, row.cost_usd, row.labels) == (2, 0.75, {})
    assert labels == ("team.a",)


@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_structured_record_label_over_a_good_resource_label_does_not_fall_back_to_the_resource(
    tmp_path, held
):
    lines = [_log_line(_request("A", **{"team.a": held}), resource={"team.a": "from-resource"})]
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert _single_row(report).labels == {}
    assert "from-resource" not in repr(report)
    assert labels == ("team.a",)


@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_good_record_label_over_a_structured_resource_label_is_kept(tmp_path, held):
    lines = [_log_line(_request("A", **{"team.a": "rec"}), resource={"team.a": held})]
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert _single_row(report).labels == {"team.a": "rec"}
    assert labels == ()


@pytest.mark.parametrize(
    ("prefix", "key", "attribute"),
    [("session", "session.id", "session_id"), ("agent", "agent.name", "agent_name")],
)
def test_a_prefix_that_makes_a_row_key_also_a_label_never_lets_the_resource_value_resurface(
    tmp_path, prefix, key, attribute
):
    request = _request("A", cost_usd=0.5)
    request[key] = _LABEL_LIST
    lines = [_log_line(request, resource={key: "from-resource"})]
    report, _ = _read_labels(tmp_path, lines, prefix=prefix)
    row = _single_row(report)
    assert getattr(row, attribute) is None  # the row-key edit's own removal, as it is today
    assert "from-resource" not in repr(report)


def test_only_the_structured_labels_are_removed_from_a_record_with_good_ones(tmp_path):
    lines = [_log_line(_request("A", **{"team.a": _LABEL_LIST, "team.b": "t", "org.x": _LABEL_LIST}))]
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert _single_row(report).labels == {"team.b": "t"}
    assert labels == ("team.a",)
    kept, _ = _read_labels(tmp_path, lines, prefix="team", where=(("org.x", "['s']"),))
    assert _single_row(kept).request_count == 1  # a label under another prefix is read as received


@pytest.mark.parametrize("envelope", _VALUE_ENVELOPES)
@pytest.mark.parametrize("empty", [[], {}])
def test_an_empty_list_and_an_empty_object_are_structured(tmp_path, envelope, empty):
    lines = [_log_line(_request("A", **{"team.a": {envelope: empty}}))]
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert _single_row(report).labels == {}
    assert labels == ("team.a",)


@pytest.mark.parametrize("held", _NOT_STRUCTURED_LABELS)
def test_numbers_booleans_text_and_absent_values_are_never_removed(tmp_path, held):
    lines = [_log_line(_request("A", **{"team.a": held}))]
    reader = _group_reader(tmp_path, lines)
    with _attempt_over(reader, prefix="team", omit_structured_row_keys=True) as attempt:
        expected = repr(_outcome(attempt.original))
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert repr(("value", report and stream_usage.ReportResult(
        state=stream_usage.ReadState.READ, report=report
    ))) == expected
    assert labels == ()


def test_run_id_label_removed_falls_back_to_the_requests_session_for_runs(tmp_path):
    lines = _group_lines(
        [
            [_request("A", **{"team.run_id": _LABEL_LIST}), _request("A", **{"team.run_id": "r"})],
            [_request("B", **{"team.run_id": _LABEL_OBJECT})],
        ]
    )
    report, labels = _read_labels(
        tmp_path, lines, prefix="team", comparison=("session.id", "A", "B")
    )
    assert (report.compare.a.run_count, report.compare.b.run_count) == (2, 1)  # "A" and "r"; "B"
    assert labels == ("team.run_id",)


def test_where_on_a_removed_label_selects_the_record_for_no_value_and_compare_none_side_does(
    tmp_path,
):
    lines = _group_lines(
        [
            [_request("A", cost_usd=0.5, **{"team.a": _LABEL_LIST})],
            [_request("B", cost_usd=0.25, **{"team.a": "t"})],
        ]
    )
    selected, _ = _read_labels(tmp_path, lines, prefix="team", where=(("team.a", "None"),))
    assert selected.rows == ()
    compared, _ = _read_labels(tmp_path, lines, prefix="team", comparison=("team.a", "None", "t"))
    assert (compared.compare.a.totals.cost_usd, compared.compare.b.totals.cost_usd) == (0.5, 0.25)


def test_a_label_is_not_named_for_a_record_the_where_leaves_out(tmp_path):
    entries = [[_request("A", **{"team.a": _LABEL_LIST})], [_request("B", **{"team.b": "x"})]]
    where = (("session.id", "B"),)
    report, labels = _read_labels(
        tmp_path, _group_lines(entries), prefix="team", where=where
    )
    assert labels == ()
    edited = _group_reader(tmp_path, _group_lines(_without_structured_labels(entries, "team")))
    with _attempt_over(edited, **_group_options(group=False, prefix="team", where=where)) as attempt:
        assert repr(attempt.original().report) == repr(report)


def test_a_label_is_not_named_for_a_left_out_session(tmp_path):
    entries = [
        [_request("A", **{"team.a": _LABEL_LIST, "team.z": _LABEL_LIST})],
        [_request("B", **{"team.a": _LABEL_OBJECT})],
    ]
    lines = _group_lines(entries)
    named = lambda left_out: _read_labels(tmp_path, lines, prefix="team", left_out=left_out)[1]
    assert named(frozenset()) == ("team.a", "team.z")
    assert named(frozenset({"A"})) == ("team.a",)  # also removed from the kept session B
    assert named(frozenset({"A", "B"})) == ()


def test_the_model_view_selection_decides_the_naming(tmp_path):
    lines = [_log_line(_request("A", model=7, **{"team.a": _LABEL_LIST}))]
    where = (("model", "7"),)  # selects the request as received, not once its model is read past
    _, text = _read_labels(tmp_path, lines, policy="agents-text", prefix="team", where=where)
    assert text == ()
    _, kept = _read_labels(tmp_path, lines, policy="agents-json", prefix="team", where=where)
    assert kept == ("team.a",)


def test_labels_come_back_sorted_by_code_point_and_once_each(tmp_path):
    entries = [
        [_request("A", **{"team.é": _LABEL_LIST, "team.a": _LABEL_LIST})],
        [_request("B", **{"team.B": _LABEL_LIST, "team.a": _LABEL_OBJECT})] * 3,
    ]
    _, labels = _read_labels(tmp_path, _group_lines(entries), prefix="team")
    assert labels == ("team.B", "team.a", "team.é")


def test_no_prefix_names_nothing(tmp_path):
    lines = [_log_line(_request("A", **{"team.a": _LABEL_LIST}))]
    report, labels = _read_labels(tmp_path, lines)
    assert _single_row(report).request_count == 1
    assert labels == ()


def test_the_received_record_is_never_altered():
    projection = _stream_read._LabelProjection("team")
    request = _record_of(
        _request("A", **{"team.a": _LABEL_LIST, "team.b": "t"}),
        resource={"team.a": _LABEL_OBJECT, "team.c": "r"},
    )
    before = (dict(request.record_attrs), dict(request.resource_attrs))
    projected = projection(request)
    assert (dict(request.record_attrs), dict(request.resource_attrs)) == before
    assert projected is not request
    assert "team.a" not in projected.record_attrs and "team.a" not in projected.resource_attrs
    assert projected.record_attrs["team.b"] == "t" and projected.resource_attrs["team.c"] == "r"
    untouched = _record_of(_request("A", **{"team.b": "t"}))
    assert projection(untouched) is untouched


def test_snapshots_are_empty_before_a_report_after_close_and_with_the_option_off(tmp_path):
    entries = [[_request("A", **{"team.a": _LABEL_LIST})], _OVERFLOWING_B]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader, **_group_options("agents-text", prefix="team")) as attempt:
        assert attempt.labels_not_used() == ()  # no report yet
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.labels_not_used() == ()  # the report failed: nothing was produced
        assert attempt.recover() is not None
        first = attempt.labels_not_used()
        assert first == ("team.a",)
        assert attempt.recover() is not None
        assert attempt.labels_not_used() == first  # a repeated recovery names the same
    assert first == ("team.a",)  # the caller's tuple outlives the attempt
    assert attempt.labels_not_used() == ()
    off = _group_reader(tmp_path, _group_lines([[_request("A", **{"team.a": "t"})]]))
    with _attempt_over(off, prefix="team", omit_structured_row_keys=True) as plain:
        plain.original()
        assert plain.labels_not_used() == ()


def test_evidence_from_a_source_read_that_fails_is_discarded(tmp_path):
    good = _log_line(_request("A", **{"team.a": _LABEL_LIST})).encode() + b"\n"
    failing = _FakePath(
        _FakeHandle([good, good], read_error=OSError(errno.EIO, "Input/output error"))
    )
    for policy in _GROUP_POLICIES:
        with _attempt_over(_fake_reader(failing), **_group_options(policy, prefix="team")) as a:
            assert a.original().report is None
            assert a.labels_not_used() == ()
    skipped = json.dumps(
        {
            "body": {
                "resourceLogs": [
                    {
                        "resource": {"attributes": []},
                        "scopeLogs": [
                            {
                                "logRecords": [
                                    {
                                        "attributes": _attributes(
                                            _request("A", **{"team.a": _LABEL_LIST})
                                        )
                                        + [{"key": ["k"], "value": {}}]
                                    }
                                ]
                            }
                        ],
                    }
                ]
            }
        }
    )
    lines = [skipped, _log_line(_request("A", **{"team.b": "t"}))]
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert report.skipped_lines == 1
    assert labels == ()  # nothing is named from the line that was skipped


def test_the_new_option_is_refused_by_nobody_else(tmp_path):
    reader = _group_reader(tmp_path, [_log_line(_request("A", **{"team.a": _LABEL_LIST}))])
    for call in (stream_usage.read_report_result, stream_usage.read_report):
        assert _outcome(lambda: call(reader, prefix="team"))[:2] == ("raised", TypeError)


# ── structured group keys, Task 2: the subagent place ────────────────────────────────────────────


def _read_subagents(tmp_path, lines, *, policy=None, group=True, **options):
    """The report an attempt gives and the subagent keys it names."""
    reader = _group_reader(tmp_path, lines)
    with _attempt_over(reader, **_group_options(policy, group=group, **options)) as attempt:
        report = attempt.original().report
        return report, attempt.subagent_keys_not_used


def _subagent_row(report):
    (row,) = report.subagent_rows
    return row


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_structured_subagent_session_id_is_read_as_absent(tmp_path, policy, held):
    lines = [_log_line(_request("A"), _completed(held))]
    report, keys = _read_subagents(tmp_path, lines, policy=policy)
    row = _subagent_row(report)
    assert (row.session_id, row.agent_type, row.count) == (None, "general", 1)
    assert (row.duration_ms, row.total_tool_uses) == (1000, 3)
    assert keys == ("session.id",)


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_structured_agent_type_is_read_as_absent(tmp_path, policy, held):
    lines = [_log_line(_request("A"), _completed("A", agent_type=held))]
    report, keys = _read_subagents(tmp_path, lines, policy=policy)
    row = _subagent_row(report)
    assert (row.session_id, row.agent_type, row.count) == ("A", None, 1)
    assert keys == ("agent_type",)


def test_both_keys_removed_name_session_id_then_agent_type(tmp_path):
    entries = [
        [_completed("A", agent_type=_LABEL_LIST)],  # agent_type is met first
        [_completed(_LABEL_OBJECT)],
    ]
    _, keys = _read_subagents(tmp_path, _group_lines(entries))
    assert keys == ("session.id", "agent_type")
    _, one_record = _read_subagents(
        tmp_path, [_log_line(_completed(_LABEL_LIST, agent_type=_LABEL_LIST))]
    )
    assert one_record == ("session.id", "agent_type")


def test_records_with_a_removed_key_share_a_row_with_records_that_carry_none(tmp_path):
    lines = [
        _log_line(
            _completed(_LABEL_LIST, agent_type="g", duration_ms=10, total_tool_uses=1),
            _completed(_MISSING, agent_type="g", duration_ms=20, total_tool_uses=2),
            _completed(_LABEL_OBJECT, agent_type="g", duration_ms=30, total_tool_uses=4),
        )
    ]
    report, keys = _read_subagents(tmp_path, lines)
    row = _subagent_row(report)
    assert (row.session_id, row.agent_type, row.count) == (None, "g", 3)
    assert (row.duration_ms, row.total_tool_uses) == (60, 7)
    assert keys == ("session.id",)


def test_a_resource_value_never_takes_the_removed_value_place(tmp_path):
    lines = [
        _log_line(
            _completed(_LABEL_LIST, agent_type=_LABEL_OBJECT),
            resource={"session.id": "from-resource", "agent_type": "from-resource"},
        )
    ]
    report, keys = _read_subagents(tmp_path, lines)
    row = _subagent_row(report)
    assert (row.session_id, row.agent_type) == (None, None)
    assert "from-resource" not in repr(report)
    assert keys == ("session.id", "agent_type")


def test_the_keys_are_named_for_a_left_out_session_and_for_a_filtered_out_row(tmp_path):
    entries = [
        [_request("G"), _completed(_LABEL_LIST)],
        [_request("A", agent=_ROW_KEY_LIST)],
        _OVERFLOWING_B,
    ]
    filtered, keys = _read_subagents(
        tmp_path, _group_lines(entries[:1]), where=(("session.id", "G"),)
    )
    assert filtered.subagents_filtered_out and filtered.subagent_rows == ()
    assert keys == ("session.id",)  # the row is not shown, the key is still named
    reader = _group_reader(tmp_path, _group_lines([entries[0], *entries[2:]]))
    with _attempt_over(reader, **_group_options("agents-text")) as attempt:
        assert _outcome(attempt.original)[0] == "raised"
        recovery = attempt.recover()
        assert [item.session_id for item in recovery.left_out] == ["B"]
        assert attempt.subagent_keys_not_used == ("session.id",)


@pytest.mark.parametrize(
    "held", [{"intValue": 7}, {"doubleValue": 1.5}, {"boolValue": True}, {"boolValue": False}]
)
def test_numbers_and_booleans_in_these_keys_are_used_as_today(tmp_path, held):
    lines = [_log_line(_request("A"), _completed(held, agent_type=held))]
    report, keys = _read_subagents(tmp_path, lines)
    plain, _ = _read_subagents(tmp_path, lines, group=False)
    assert keys == () and repr(report) == repr(plain)


def test_other_attributes_of_a_subagent_record_are_never_touched(tmp_path):
    record = _completed("A", duration_ms=_LABEL_LIST, total_tool_uses=_LABEL_OBJECT)
    lines = [_log_line(_request("A"), record)]
    report, keys = _read_subagents(tmp_path, lines)
    plain, _ = _read_subagents(tmp_path, lines, group=False)
    assert keys == () and repr(report) == repr(plain)
    assert _subagent_row(report).count == 1  # the record is read as it always was


def test_other_events_keep_a_structured_session_id(tmp_path):
    lines = [_log_line(_request(_LABEL_LIST, cost_usd=0.5), _completed("A"))]
    reader = _group_reader(tmp_path, lines)
    with _attempt_over(reader, **_group_options()) as attempt:
        report = attempt.original().report
        assert attempt.subagent_keys_not_used == ()
        assert attempt.row_keys_not_used() == ("session.id",)  # the row-key edit alone takes it
    assert _subagent_row(report).session_id == "A"
    other_event = _completed("A", **{"event.name": "other", "session.id": _LABEL_LIST})
    other = [_log_line(_request("A"), other_event)]
    assert _read_subagents(tmp_path, other)[1] == ()


def test_repetition_gives_one_name(tmp_path):
    lines = [_log_line(*([_completed(_LABEL_LIST, agent_type=_LABEL_OBJECT)] * 5))] * 3
    _, keys = _read_subagents(tmp_path, lines)
    assert keys == ("session.id", "agent_type")


def test_subagent_snapshot_is_empty_before_a_report_with_the_option_off_and_after_close(tmp_path):
    entries = [[_completed(_LABEL_LIST)], _OVERFLOWING_B]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader, **_group_options("agents-text")) as attempt:
        assert attempt.subagent_keys_not_used == ()
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.subagent_keys_not_used == ()
        assert attempt.recover() is not None
        first = attempt.subagent_keys_not_used
        assert first == ("session.id",)
        assert attempt.recover() is not None and attempt.subagent_keys_not_used == first
    assert first == ("session.id",) and attempt.subagent_keys_not_used == ()
    off = _group_reader(tmp_path, [_log_line(_request("A"), _completed("A"))])
    with _attempt_over(off, omit_structured_row_keys=True) as plain:
        plain.original()
        assert plain.subagent_keys_not_used == ()


def test_subagent_evidence_from_a_source_read_that_fails_is_discarded(tmp_path):
    good = _log_line(_completed(_LABEL_LIST)).encode() + b"\n"
    failure = OSError(errno.EIO, "Input/output error")
    failing = _FakePath(_FakeHandle([good, good], read_error=failure))
    for policy in _GROUP_POLICIES:
        with _attempt_over(_fake_reader(failing), **_group_options(policy)) as attempt:
            assert attempt.original().report is None
            assert attempt.subagent_keys_not_used == ()
    skipped = json.dumps(
        {
            "body": {
                "resourceLogs": [
                    {
                        "resource": {"attributes": []},
                        "scopeLogs": [
                            {
                                "logRecords": [
                                    {
                                        "attributes": _attributes(_completed(_LABEL_LIST))
                                        + [{"key": ["k"], "value": {}}]
                                    }
                                ]
                            }
                        ],
                    }
                ]
            }
        }
    )
    report, keys = _read_subagents(tmp_path, [skipped, _log_line(_completed("A"))])
    assert report.skipped_lines == 1 and keys == ()


# ── structured group keys, Task 3: the metric place ──────────────────────────────────────────────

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


# ── structured group keys: the option off, at the subagent and the metric place ──────────────────
# Added by the code-integrity review. tl_instruction.md Task 1: "With the option off, every path,
# failure and result is what it is today"; Task 3: "with the option off `_MetricFold` calls it
# exactly as today". The option-off cases above hold a text subagent key and a text metric session,
# so an edit applied whatever the option would pass them; these hold the structured value.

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


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("stream", _OFF_STREAMS)
def test_the_option_off_reads_a_structured_subagent_key_and_metric_session_as_it_always_did(
    tmp_path, policy, stream
):
    logs, metrics = _OFF_STREAMS[stream]
    for off in ({}, {"omit_structured_group_keys": False}):
        reader = _group_reader(tmp_path, logs, metrics)
        today = _outcome(lambda: stream_usage.read_report_result(reader))
        assert today[:2] == ("raised", TypeError)  # the library path the option leaves alone
        options = _group_options(policy, group=False, **off)
        with _attempt_over(reader, **options) as attempt:
            assert _outcome(attempt.original) == today
            assert attempt.subagent_keys_not_used == ()
            assert attempt.metric_keys_not_used == ()


# ── An unasked session's models: `agents` leaves it out or reads past them ────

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


@pytest.mark.parametrize("order", ["text first", "number first"])
@pytest.mark.parametrize("kind", sorted(_NUMBER_MODELS))
def test_an_unasked_sessions_text_and_number_models_leave_the_match_in_place(kind, order):
    models = ["m", _NUMBER_MODELS[kind]]
    models = models if order == "text first" else models[::-1]
    lines = [
        _log_line(_request("A")),
        *(_log_line(_request("U", model=model)) for model in models),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)
    assert _lookup_over(_LinePort(lines[::-1]), ["A"]) == ("A",)


@pytest.mark.parametrize("position", ["before", "between", "after"])
@pytest.mark.parametrize("models", ["list", "object", "text beside list"])
def test_an_unasked_sessions_structured_model_leaves_the_match_in_place(models, position):
    unasked = {
        "list": [_STRUCTURED_MODELS["list"]],
        "object": [_STRUCTURED_MODELS["object"]],
        "text beside list": ["m", _STRUCTURED_MODELS["list"]],
    }[models]
    bad = [_log_line(_request("U", model=model)) for model in unasked]
    first = _log_line(_request("A"))
    second = _log_line(_request("A2", agent="a2"))
    lines = {
        "before": [*bad, first, second],
        "between": [first, *bad, second],
        "after": [first, second, *bad],
    }[position]
    assert _lookup_over(_LinePort(lines), ["A", "A2", "absent"]) == ("A", "A2")
    assert _lookup_over(_LinePort(lines), ["absent", "A2", "A", "A2"]) == ("A2", "A")


def test_a_text_and_number_model_alone_or_in_distinct_rows_keeps_its_old_answer():
    # `O` is asked and overflows, so it is left out only when `agents` finishes. The unasked
    # session's cost too large for a float stops `agents` unless the session is left out, and a
    # scalar model alone, or text and a scalar in rows of their own, leaves nothing out.
    overflowing = _rows_costing("O", 1e308, 1e308)
    stopper = _log_line(_request("U", agent="stopper", cost_usd=10**400))
    alone = [_log_line(_request("U", model=7)), stopper]
    distinct = [
        _log_line(_request("U", agent="a1", model="m")),
        _log_line(_request("U", agent="a2", model=7)),
        stopper,
    ]
    for unasked in (alone, distinct):
        lines = [_log_line(_request("A")), *overflowing, *unasked]
        assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A", "O")


def test_own_structured_values_beside_an_unasked_mixed_session_keep_the_match():
    own = _request("A", model=_STRUCTURED_MODELS["list"], run=_STRUCTURED_MODELS["object"])
    lines = [
        _log_line(own),
        _log_line(_request("U", model="m")),
        _log_line(_request("U", model=7)),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize("shape", sorted(_STRUCTURED_MODELS))
def test_an_overflowing_asked_session_beside_clean_b_and_an_unasked_list_model_answers_b_alone(
    shape,
):
    lines = [
        *_rows_costing("A", 1e308, 1e308),
        _log_line(_request("B")),
        _log_line(_request("U", model=_STRUCTURED_MODELS[shape])),
    ]
    assert _lookup_over(_LinePort(lines), ["A", "B"]) == ("B",)
    assert _lookup_over(_LinePort(lines), ["B", "A"]) == ("B",)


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


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("seed", range(40))
def test_the_answer_equals_the_answer_with_each_value_made_ordinary(seed, spilling, monkeypatch):
    if spilling:
        _spilling(monkeypatch)
    stream, ordinary, asked = _generated_stream(seed)

    expected = _lookup_outcome(ordinary, asked)

    assert expected[0] == "value", (seed, asked)
    assert _lookup_outcome(stream, asked) == expected, (seed, asked)
    assert expected[1] == tuple(
        dict.fromkeys(session for session in asked if session in expected[1])
    ), (seed, asked)  # distinct ids, in the order first asked


@pytest.mark.parametrize("spilling", [False, True])
def test_a_late_record_changes_an_unasked_sessions_recovery(spilling, monkeypatch):
    # `O` is asked and overflows; it is left out only if `agents` finishes. `U`'s cost too large
    # for a float stops `agents`, unless `U` is left out for its models, which depends on whether
    # its text and number models share a row: a record that arrives late decides it.
    if spilling:
        _spilling(monkeypatch)
    overflowing = _rows_costing("O", 1e308, 1e308)
    stopper = _log_line(_request("U", agent="stopper", cost_usd=10**400))
    text = _log_line(_request("U", agent="same", model="m"))
    number_same_row = _log_line(_request("U", agent="same", model=7))
    number_other_row = _log_line(_request("U", agent="other", model=7))
    filler = [_log_line(_request("F", agent=f"filler-{n}")) for n in range(8)]
    base = [_log_line(_request("A")), *overflowing]

    for arrival in itertools.permutations([text, number_same_row, stopper]):
        lines = [*base, arrival[0], *filler, arrival[1], *filler, arrival[2]]
        assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A",), arrival
    for arrival in itertools.permutations([text, number_other_row, stopper]):
        lines = [*base, arrival[0], *filler, arrival[1], *filler, arrival[2]]
        assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A", "O"), arrival
    # Without the late number, `U` is clean and its stopper stops the command.
    assert _lookup_over(_LinePort([*base, text, *filler, stopper]), ["A", "O"]) == ("A", "O")


def test_a_session_that_is_not_recoverable_still_stops_the_lookup_beside_a_recovered_one():
    overflowing = _rows_costing("O", 1e308, 1e308)
    recovered = [
        _log_line(_request("U", model="m")),
        _log_line(_request("U", model=7)),
    ]
    stopper = _log_line(_request("V", agent="stopper", cost_usd=10**400))
    lines = [_log_line(_request("A")), *overflowing, *recovered, stopper]
    # `agents` stops on `V`, so the answer is the one the lookup gave before this change, which
    # raised on `U`'s models (the stopped-stream boundary).
    assert _lookup_outcome(lines, ["A", "O"]) == ("raised", TypeError)


# ── A session agents leaves out, the two owner-ruled cases and the stopped-stream boundary ────


def _one_row_costing(session, *costs, agent="one-row"):
    """One record for each cost, all in the one row of `agent`."""
    return [_log_line(_request(session, agent=agent, cost_usd=cost)) for cost in costs]


_CLEAN_B = _log_line(_request("B"))
_STOPPER = _log_line(_request("U", agent="stopper", cost_usd=10**400))


def test_an_asked_session_with_two_overflowing_costs_gets_no_pointer():
    across_rows = _rows_costing("A", 1e308, 1e308)
    assert _lookup_over(_LinePort(across_rows), ["A"]) == ()
    assert _lookup_over(_LinePort([*across_rows, _CLEAN_B]), ["A", "B"]) == ("B",)
    # In one row, the session's own sum fails and it is left out alone.
    same_row = _one_row_costing("A", 1e308, 1e308)
    assert _lookup_outcome(same_row, ["A"]) == ("value", ())
    assert _lookup_outcome([*same_row, _CLEAN_B], ["A", "B"]) == ("value", ("B",))


@pytest.mark.parametrize("extra", ["nothing", "a list run id", "a structured model"])
def test_an_asked_session_with_text_and_number_models_gets_no_pointer(extra):
    # The session is left out for its models, and no other session asked with it loses its place.
    # With the list run id taken off, the two records are one row (the other has none).
    listed = extra == "a list run id"
    lines = [
        _log_line(_request("A", model="m", run=_UNHASHABLE if listed else "r1")),
        _log_line(_request("A", model=7, run=_MISSING if listed else "r1")),
    ]
    if extra == "a structured model":
        lines.append(_log_line(_request("A", agent="other", model=_UNHASHABLE)))
    assert _lookup_outcome(lines, ["A"]) == ("value", ())
    assert _lookup_outcome([*lines, _CLEAN_B], ["A", "B"]) == ("value", ("B",))


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize(
    "unasked",
    [
        pytest.param(_one_row_costing("U", 1e308, 1e308), id="a row whose costs overflow"),
        pytest.param([_log_line(_request("U", run=_UNHASHABLE))], id="a structured row key"),
        pytest.param(
            [_log_line(_request("U", run=_UNHASHABLE)), *_one_row_costing("U", 1e308, 1e308)],
            id="a structured row key and a row whose costs overflow",
        ),
    ],
)
def test_an_overflowing_session_beside_an_unasked_blocker_agents_recovers_from_gets_no_pointer(
    unasked, spilling, monkeypatch
):
    # The owner-ruled cases: `agents` finishes and leaves `A` out, where the lookup used to keep it.
    if spilling:
        _spilling(monkeypatch)
    lines = [*_rows_costing("A", 1e308, 1e308), *unasked]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()
    assert _lookup_over(_LinePort([*unasked, *lines]), ["A"]) == ()
    assert _lookup_over(_LinePort([*lines, _CLEAN_B]), ["A", "B"]) == ("B",)


def test_an_overflowing_session_beside_a_cost_too_large_for_a_float_keeps_its_old_answer():
    lines = [*_rows_costing("A", 1e308, 1e308), _STOPPER]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)
    assert _lookup_over(_LinePort(lines[::-1]), ["A"]) == ("A",)


_STOPPING_NEIGHBOURS = {
    "an unasked list model": [_log_line(_request("W", model=_UNHASHABLE))],
    "an unasked object model": [_log_line(_request("W", model={"stringValue": {"n": "x"}}))],
    "an unasked text and number model": [
        _log_line(_request("W", model="m")),
        _log_line(_request("W", model=7)),
    ],
}


@pytest.mark.parametrize("place", ["before", "after", "around"])
@pytest.mark.parametrize("name", sorted(_STOPPING_NEIGHBOURS))
def test_a_structured_value_before_or_after_a_stopping_cost_keeps_the_baseline_answer(name, place):
    # `agents` stops on the cost too large for a float, so the answer is the one the lookup gave
    # before this change, whatever sits beside the cost: the unasked model that stops the lookup
    # there is raised, and no id is newly matched.
    neighbour = _STOPPING_NEIGHBOURS[name]
    base = [*_rows_costing("A", 1e308, 1e308), _CLEAN_B]
    lines = {
        "before": [*neighbour, _STOPPER, *base],
        "after": [_STOPPER, *base, *neighbour],
        "around": [neighbour[0], _STOPPER, *base, *neighbour[1:]],
    }[place]
    assert _lookup_outcome(lines, ["A", "B"]) == ("raised", TypeError)


@pytest.mark.parametrize("place", ["before", "after"])
def test_an_asked_sessions_own_structured_model_beside_a_stopping_cost_keeps_the_baseline(place):
    own = _log_line(_request("A", model=_UNHASHABLE))
    lines = [_STOPPER, own] if place == "after" else [own, _STOPPER]
    # The baseline fails the call on the asked session's own list model.
    assert _lookup_outcome(lines, ["A"]) == ("raised", TypeError)


def test_an_unasked_structured_key_beside_a_stopping_cost_keeps_the_baseline_answer():
    lines = [
        *_rows_costing("A", 1e308, 1e308),
        _log_line(_request("W", run=_UNHASHABLE)),
        _STOPPER,
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize("spilling", [False, True])
def test_a_recoverably_excluded_unasked_session_does_not_keep_an_apparent_blocker(
    spilling, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    overflowing = [_log_line(_request("A")), *_rows_costing("O", 1e308, 1e308)]
    # `U`'s costs overflow in one row, so `agents` leaves it out, and the cost too large for a
    # float on its other row goes with it: nothing stops the command and `O` is left out.
    left_out = [*_one_row_costing("U", 1e308, 1e308), _STOPPER]
    assert _lookup_over(_LinePort([*overflowing, *left_out]), ["A", "O"]) == ("A",)
    assert _lookup_over(_LinePort([*left_out, *overflowing]), ["A", "O"]) == ("A",)
    # A session that is not recoverable still stops it.
    assert _lookup_over(_LinePort([*overflowing, _STOPPER]), ["A", "O"]) == ("A", "O")
    still_stopped = [*overflowing, *left_out, _log_line(_request("V", cost_usd=10**400))]
    assert _lookup_over(_LinePort(still_stopped), ["A", "O"]) == ("A", "O")


@pytest.mark.parametrize("spilling", [False, True])
def test_a_left_out_session_stays_left_out_when_key_removal_merges_rows(spilling, monkeypatch):
    if spilling:
        _spilling(monkeypatch)
    # Taking the list `workflow.run_id` off its record puts the two costs in one row, which
    # overflows, so `U` is left out and its other row's cost too large for a float stops nothing.
    merged = [
        _log_line(_request("U", agent="x", run=_UNHASHABLE, cost_usd=1e308)),
        _log_line(_request("U", agent="x", run=_MISSING, cost_usd=1e308)),
    ]
    lines = [_log_line(_request("A")), *_rows_costing("O", 1e308, 1e308), *merged, _STOPPER]
    assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A",)
    # With the two rows told apart they add up, `U` stays, and its cost stops the command.
    apart = [
        _log_line(_request("U", agent="x", run="r1", cost_usd=1e308)),
        _log_line(_request("U", agent="x", run="r2", cost_usd=1e308)),
    ]
    lines = [_log_line(_request("A")), *_rows_costing("O", 1e308, 1e308), *apart, _STOPPER]
    assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A", "O")


@pytest.mark.parametrize("spilling", [False, True])
def test_a_ranked_intermediate_overflow_with_later_cancellation_keeps_its_answer(
    spilling, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    blocker = _one_row_costing("U", 1e308, 1e308)  # recoverable: `agents` finishes
    cancelled = _rows_costing("A", 1e308, -1e308, 1e308 / 4)
    overflowing = _rows_costing("A", 1e308, 1e308, -1e308)
    assert _lookup_over(_LinePort([*cancelled, *blocker]), ["A"]) == ("A",)
    assert _lookup_over(_LinePort([*overflowing, *blocker]), ["A"]) == ()


@pytest.mark.parametrize("beside", ["nothing", "an unasked list model", "an own list run id"])
@pytest.mark.parametrize("failure", ["a one-row overflow", "text and a number"])
def test_an_asked_rows_own_one_row_failure_leaves_only_its_session_out_beside_structured_values(
    failure, beside
):
    own = {
        "a one-row overflow": (_one_row_costing("A", 1e308, 1e308), OverflowError),
        "text and a number": (
            [_log_line(_request("A", model="m")), _log_line(_request("A", model=7))],
            TypeError,
        ),
    }[failure]
    extra = {
        "nothing": [],
        "an unasked list model": [_log_line(_request("U", model=_UNHASHABLE))],
        "an own list run id": [_log_line(_request("A", agent="other", run=_UNHASHABLE))],
    }[beside]
    outcome = _lookup_outcome([*own[0], _CLEAN_B, *extra], ["A", "B"])
    assert outcome == ("value", ("B",))


# ── A fault in any scratch-store operation gives no partial answer ───────────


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


@pytest.mark.parametrize("stopped", [False, True])
def test_a_failure_in_any_scratch_store_operation_gives_no_partial_answer(
    stopped, monkeypatch, capsys
):
    import sqlite3

    from ka_telemetry import transcript_notes

    _spilling(monkeypatch)
    lines = _stream_touching_every_store()
    if stopped:  # the lookup as it was answers, from stores of its own
        lines.append(_STOPPER)
    asked = ("A", "O", "B")
    # Both readings take their one read of the source and one scratch directory, and no ids
    # asked reads and allocates nothing.
    port = _LinePort(lines)
    _lookup_outcome_over(port, asked)
    assert port.read_paths == [_STREAM / "logs.jsonl"] and port.scratch_allocations == 1
    idle = _LinePort(lines)
    assert _lookup_over(idle, []) == ()
    assert idle.read_paths == [] and idle.scratch_allocations == 0
    real = sqlite3.connect
    # The stream that stops `agents` is answered as the lookup answered it before, which raised.
    expected = _lookup_outcome(lines, list(asked))
    assert expected == (("raised", TypeError) if stopped else ("value", ("A", "B")))

    def faulting_at(at):
        fault = _FaultAt(at)

        def connect(path, *args, **kwargs):
            return _FaultyDatabase(real(path, *args, **kwargs), fault)

        monkeypatch.setattr(sqlite3, "connect", connect)
        return fault

    faulted = 0
    for at in range(1, 5_000):
        fault = faulting_at(at)
        files = _WatchedFiles()
        reader = stream_usage.Reader(files=_WatchedFilesOver(files, lines), directory=_STREAM)
        outcome = None
        try:
            outcome = ("value", stream_usage.agent_session_matches(asked, reader))
        except sqlite3.OperationalError as failure:
            assert str(failure).startswith("injected at"), failure
            faulted += 1
            # The helper swallows the same fault, silently.
            faulting_at(at)
            capsys.readouterr()
            assert transcript_notes.matched_sessions(list(asked), reader) == ()
            assert capsys.readouterr() == ("", "")
        except TypeError as failure:
            outcome = ("raised", type(failure))
        if outcome is not None and not fault.fired:
            # No operation was left to fail: the whole answer, and only the whole answer.
            assert outcome == expected
            assert files.directories and not any(path.exists() for path in files.directories)
            break
        assert files.directories and not any(path.exists() for path in files.directories)
    else:
        pytest.fail("the lookup kept making scratch operations")
    assert faulted >= 20  # a lookup that touched every store is faulted in many places


@pytest.mark.parametrize("shape", sorted(_STRUCTURED_MODELS))
def test_an_unasked_structured_model_does_not_leave_its_session_out_beside_its_own_stopping_cost(
    shape,
):
    # A list or an object is read past, so `U` is not left out for it, and its cost too large for
    # a float stops `agents`: the answer is the one the lookup gave before, which raised on `U`'s
    # model. Were `U` left out for the model, nothing would stop `agents` and `O` would go.
    model = _STRUCTURED_MODELS[shape]
    lines = [
        _log_line(_request("A")),
        *_rows_costing("O", 1e308, 1e308),
        _log_line(_request("U", agent="structured", model=model)),
        _STOPPER,
    ]
    assert _lookup_outcome(lines, ["A", "O"]) == ("raised", TypeError)


# ── A session `agents` leaves out loses only its own pointer ─────────────────
#
# Form one is a session whose two requests each cost `1e308` (one row, whose sum cannot be taken);
# form two is a session whose two requests hold `"m"` and the integer `7` as the model (one row,
# whose models cannot be compared). Every case here builds a real `logs.jsonl` in a scratch
# directory and asks through the real reader; the oracle for what `agents` shows is the real
# command (`tests/e2e/test_session_pointer_unusable.py`), never this lookup.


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


@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
def test_a_left_out_session_takes_no_other_sessions_pointer(form, tmp_path):
    lines = [_CLEAN_A, *_LEFT_OUT_FORMS[form]()]
    assert _asked_of(tmp_path, lines, ["A", "B"]) == ("A",)


@pytest.mark.parametrize("a_first", [True, False])
@pytest.mark.parametrize("asked", [["A", "B"], ["B", "A"]])
@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
def test_the_answer_does_not_depend_on_record_or_ask_order(form, asked, a_first, tmp_path):
    bad = _LEFT_OUT_FORMS[form]()
    lines = [_CLEAN_A, *bad] if a_first else [*bad, _CLEAN_A]
    assert _asked_of(tmp_path, lines, asked) == ("A",)
    assert _asked_of(tmp_path, lines[::-1], asked) == ("A",)


@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
def test_a_left_out_session_asked_alone_gets_no_pointer(form, tmp_path):
    lines = [_CLEAN_A, *_LEFT_OUT_FORMS[form]()]
    assert _asked_of(tmp_path, lines, ["B"]) == ()


def test_every_asked_session_left_out_gives_no_pointer(tmp_path):
    lines = [*_form_one("A"), *_form_two("B")]
    assert _asked_of(tmp_path, lines, ["A", "B"]) == ()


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


@pytest.mark.parametrize("name", sorted(_DOMAIN_STREAMS))
def test_the_domain_is_what_agents_leaves_out_not_two_values(name, tmp_path):
    assert _asked_of(tmp_path, [_CLEAN_A, *_DOMAIN_STREAMS[name]], ["A", "B"]) == ("A",)


def test_two_forms_beside_each_other_leave_out_both(tmp_path):
    lines = [_CLEAN_A, *_form_one("B"), *_form_two("C")]
    assert _asked_of(tmp_path, lines, ["A", "B", "C"]) == ("A",)


def test_a_left_out_session_beside_a_list_model_on_a_clean_one(tmp_path):
    lines = [_log_line(_request("A", cost_usd=0.25, model=_UNHASHABLE)), *_form_one("B")]
    assert _asked_of(tmp_path, lines, ["A", "B"]) == ("A",)


@pytest.mark.parametrize("clean_first", [True, False])
def test_one_bad_row_removes_its_whole_session(clean_first, tmp_path):
    clean = _log_line(_request("B", agent="clean", cost_usd=0.5))
    bad_row = _form_two("B")
    lines = [clean, *bad_row] if clean_first else [*bad_row, clean]
    assert _asked_of(tmp_path, [_CLEAN_A, *lines], ["A", "B"]) == ("A",)
    assert _asked_of(tmp_path, [_CLEAN_A, *lines], ["B"]) == ()


@pytest.mark.parametrize("spilling", [False, True])
def test_survivors_come_back_once_in_first_asked_order(spilling, tmp_path, monkeypatch):
    if spilling:
        _spilling(monkeypatch)
    lines = [
        _log_line(_request("C", agent="c")),
        *_form_two("X"),
        _log_line(_request("A", agent="a")),
        _log_line(_request("B", agent="b")),
    ]
    asked = ["B", "X", "A", "B", "C", "absent", "A"]
    assert _asked_of(tmp_path, lines, asked) == ("B", "A", "C")
    assert _asked_of(tmp_path, lines, ["C", "A", "B"]) == ("C", "A", "B")


def test_an_empty_ask_reads_no_file_and_allocates_no_scratch():
    port = _LinePort([_CLEAN_A, *_form_one()])
    assert _lookup_over(port, []) == ()
    assert port.read_paths == [] and port.scratch_allocations == 0


@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
def test_an_asked_session_seen_only_on_a_tool_result_is_not_matched(form, tmp_path):
    only_a_result = _log_line(_request("T") | {"event.name": "tool_result"})
    lines = [_CLEAN_A, only_a_result, *_LEFT_OUT_FORMS[form]()]
    assert _asked_of(tmp_path, lines, ["A", "B", "T"]) == ("A",)


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "stopping_row",
    ["a retained session", "an oversized asked session", "a session left out by another row"],
)
def test_a_stream_agents_stops_on_gives_the_old_answer(
    stopping_row, reverse, spilling, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    big = _log_line(_request("C", cost_usd=10**400))
    stopper = {
        "a retained session": [big],
        "an oversized asked session": [_log_line(_request("O", cost_usd=10**400))],
        "a session left out by another row": [
            # `C` is left out for its models, so its oversized cost stops nothing: no old answer.
            big,
            *_form_two("C"),
        ],
    }[stopping_row]
    base = [_CLEAN_A, *_form_one("B"), *stopper]
    lines = base[::-1] if reverse else base
    if stopping_row == "a session left out by another row":
        # Nothing stops `agents`: `B` alone is left out, and `C` is not asked.
        assert _lookup_outcome(lines, ["A", "B"]) == ("value", ("A",))
        return
    # Where `agents` stops, the answer is the one the lookup gave before: `B`'s own row raised.
    assert _lookup_outcome(lines, ["A", "B"]) == ("raised", OverflowError)
    assert _lookup_outcome(lines, ["A"]) == ("value", ("A",))


def test_form_one_beside_an_oversized_session_keeps_the_old_answers():
    lines = [_CLEAN_A, *_form_one("B"), _log_line(_request("C", cost_usd=10**400))]
    assert _lookup_outcome(lines, ["A", "B"]) == ("raised", OverflowError)
    assert _lookup_outcome(lines, ["A"]) == ("value", ("A",))


@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
@pytest.mark.parametrize("beside", ["an asked structured model", "an asked structured row key",
                                    "an unasked mixed-type model"])
def test_item_9_cases_keep_their_answer_beside_a_left_out_session(beside, form, tmp_path):
    if beside == "an asked structured model":
        a = [_log_line(_request("A", model=_UNHASHABLE))]
    elif beside == "an asked structured row key":
        a = [_log_line(_request("A", run=_UNHASHABLE))]
    else:
        a = [_CLEAN_A, _log_line(_request("U", model="m")), _log_line(_request("U", model=7))]
    assert _asked_of(tmp_path, a, ["A"]) == ("A",)
    assert _asked_of(tmp_path, [*a, *_LEFT_OUT_FORMS[form]()], ["A", "B"]) == ("A",)


def test_structured_removal_that_merges_row_keys_still_judges_the_session_by_its_own_rows(tmp_path):
    # Two of A's records differ only in a structured run id, which is read past: one row, clean.
    a = [
        _log_line(_request("A", run=_UNHASHABLE)),
        _log_line(_request("A", run=_MISSING)),
    ]
    assert _asked_of(tmp_path, [*a, *_form_two("B")], ["A", "B"]) == ("A",)


def _stream_with_recoverable_rejections():
    """Valid records for every store, then sessions `agents` leaves out by a row of their own."""
    return [*_stream_touching_every_store(), *_form_two("R"), *_form_one("Q")]


_REJECTING_ASK = ("A", "O", "R", "B", "Q")


def test_a_failure_after_a_recoverable_rejection_gives_no_partial_answer(capsys):
    from ka_telemetry import transcript_notes

    lines = _stream_with_recoverable_rejections()
    assert _lookup_over(_LinePort(lines), _REJECTING_ASK) == ("A", "B")
    for failing in (
        {"failure": RuntimeError("the read failed")},
        {"scratch_failure": OSError("no scratch")},
    ):
        port = _LinePort(lines, **failing)
        with pytest.raises((RuntimeError, OSError)):
            _lookup_over(port, _REJECTING_ASK)
        capsys.readouterr()
        assert transcript_notes.matched_sessions(list(_REJECTING_ASK), stream_usage.Reader(
            files=_LinePort(lines, **failing), directory=_STREAM)) == ()
        assert capsys.readouterr() == ("", "")


def test_a_genuine_failure_gives_no_partial_answer(monkeypatch, capsys):
    import sqlite3

    from ka_telemetry import transcript_notes

    _spilling(monkeypatch)
    lines = _stream_with_recoverable_rejections()
    port = _LinePort(lines)
    assert _lookup_over(port, _REJECTING_ASK) == ("A", "B")
    assert port.read_paths == [_STREAM / "logs.jsonl"] and port.scratch_allocations == 1
    real = sqlite3.connect

    def faulting_at(at):
        fault = _FaultAt(at)

        def connect(path, *args, **kwargs):
            return _FaultyDatabase(real(path, *args, **kwargs), fault)

        monkeypatch.setattr(sqlite3, "connect", connect)
        return fault

    faulted = 0
    for at in range(1, 5_000):
        fault = faulting_at(at)
        files = _WatchedFiles()
        reader = stream_usage.Reader(files=_WatchedFilesOver(files, lines), directory=_STREAM)
        outcome = None
        try:
            outcome = stream_usage.agent_session_matches(_REJECTING_ASK, reader)
        except sqlite3.OperationalError as failure:
            assert str(failure).startswith("injected at"), failure
            faulted += 1
            faulting_at(at)
            capsys.readouterr()
            assert transcript_notes.matched_sessions(list(_REJECTING_ASK), reader) == ()
            assert capsys.readouterr() == ("", "")
        if outcome is not None and not fault.fired:
            assert outcome == ("A", "B")  # the whole answer, and only the whole answer
            assert files.directories and not any(path.exists() for path in files.directories)
            break
        assert outcome is None  # a fault that fired never leaves a partial tuple behind
        assert files.directories and not any(path.exists() for path in files.directories)
    else:
        pytest.fail("the lookup kept making scratch operations")
    assert faulted >= 20


@pytest.mark.parametrize("spilling", [False, True])
def test_a_stopped_stream_raises_what_a_row_merged_by_structured_removal_raised_before(
    spilling, monkeypatch
):
    # With the list run id taken off, `B`'s two records are one row whose costs cannot be added; the
    # lookup as it was before keeps them two rows, which it would answer. Where `agents` stops on
    # `C`, the answer is the one `ad758a4` gave, the row's own failure raised.
    if spilling:
        _spilling(monkeypatch)
    merged = [
        _log_line(_request("B", run=_UNHASHABLE, cost_usd=1e308)),
        _log_line(_request("B", run=_MISSING, cost_usd=1e308)),
    ]
    stopper = _log_line(_request("C", cost_usd=10**400))
    assert _lookup_outcome([_CLEAN_A, *merged, stopper], ["A", "B"]) == ("raised", OverflowError)
    # Without the value that stops `agents`, `B` is left out alone.
    assert _lookup_outcome([_CLEAN_A, *merged], ["A", "B"]) == ("value", ("A",))


@pytest.mark.parametrize("first", ["int first", "bool first"])
def test_sessions_whose_row_keys_are_equal_in_python_are_judged_by_the_row_agents_builds(first):
    # `1` and `True` are sessions "1" and "True" whose records share one row key; the row holds
    # text and a number, so `agents` shows neither, and neither asked id may be answered.
    pair = [
        _log_line(_request(1, model="m", cost_usd=1)),
        _log_line(_request(True, model=7, cost_usd=1)),
    ]
    lines = [_CLEAN_A, *(pair if first == "int first" else pair[::-1])]
    assert _lookup_outcome(lines, ["1", "True", "A"]) == ("value", ("A",))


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


@pytest.mark.parametrize("error,form", [(OverflowError, _form_one), (TypeError, _form_two)])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("spilling", [False, True])
def test_form_one_and_form_two_beside_a_too_large_value_raise_as_they_did(
    spilling, reverse, form, error, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    base = [_CLEAN_A, *form("B"), _log_line(_request("C", cost_usd=10**400))]
    lines = base[::-1] if reverse else base
    assert _lookup_outcome(lines, ["A", "B"]) == ("raised", error)
    # Unasked, form two's models still stopped the lookup as it was before, and form one's did not.
    unasked = ("raised", TypeError) if error is TypeError else ("value", ("A",))
    assert _lookup_outcome(lines, ["A"]) == unasked


@pytest.mark.parametrize("form", [_form_one, _form_two], ids=["form one", "form two"])
@pytest.mark.parametrize("numeric_first", [False, True])
def test_sessions_of_text_and_of_numbers_finish_agents_and_the_lookup_answers_as_it_shows(
    numeric_first, form, tmp_path
):
    # `agents` orders text before numbers, so a stream naming sessions by both finishes (CP-871),
    # and the lookup answers as it shows: `B` is left out alone, `7` and `A` keep their place
    # (CP-881, CP-882). The exclusion of `B` and the clean neighbour hold in this successful report.
    numeric = _log_line(_request(7, cost_usd=1))
    lines = [_CLEAN_A, *form("B")]
    lines = [numeric, *lines] if numeric_first else [*lines, numeric]
    assert [_agents_command(tmp_path, lines, s) for s in ("A", "B", "7")] == [
        (0, True), (0, False), (0, True)
    ]
    assert _lookup_outcome(lines, ["A", "B"]) == ("value", ("A",))
    assert _lookup_outcome(lines, ["A"]) == ("value", ("A",))
    assert _lookup_outcome(lines, ["A", "B", "7"]) == ("value", ("A", "7"))


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("form", [_form_one, _form_two], ids=["form one", "form two"])
def test_a_left_out_session_beside_a_numeric_one_takes_only_its_own_pointer_on_every_mix(
    form, reverse, spilling, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    lines = [_CLEAN_A, *form("B"), _log_line(_request(7, cost_usd=1))]
    lines = lines[::-1] if reverse else lines
    assert _lookup_outcome(lines, ["A", "B", "7"]) == ("value", ("A", "7"))
    assert _lookup_outcome(lines, ["7", "B", "A", "7"]) == ("value", ("7", "A"))


@pytest.mark.parametrize("spilling", [False, True])
def test_an_ordinary_numeric_session_beside_a_too_large_value_keeps_the_old_answer(
    spilling, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    huge = _log_line(_request("C", cost_usd=10**400))
    clean = [_CLEAN_A, _log_line(_request(7, cost_usd=1)), huge]
    assert _lookup_outcome(clean, ["A", "7"]) == ("value", ("A", "7"))
    assert _lookup_outcome(clean, ["C"]) == ("value", ("C",))
    # A left-out session beside it keeps the failure the lookup held before.
    held = [_CLEAN_A, *_form_one("B"), _log_line(_request(7, cost_usd=1)), huge]
    assert _lookup_outcome(held, ["A", "B", "7"]) == ("raised", OverflowError)
    assert _lookup_outcome(held, ["A", "7"]) == ("value", ("A", "7"))


@pytest.mark.parametrize("spilling", [False, True])
def test_a_numeric_session_left_out_beside_text_ones_stops_nothing(spilling, tmp_path, monkeypatch):
    left_out = [_log_line(_request(7, model="m")), _log_line(_request(7, model=9))]
    lines = [_CLEAN_A, *_form_one("B"), *left_out]
    assert _agents_command(tmp_path, lines, "A") == (0, True)
    if spilling:
        _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["A", "B", "7"]) == ("value", ("A",))


@pytest.mark.parametrize("spilling", [False, True])
def test_numeric_sessions_beside_only_left_out_text_ones_keep_their_place(
    spilling, tmp_path, monkeypatch
):
    lines = [_log_line(_request(7, cost_usd=1)), *_form_one("B"), *_form_two("C")]
    assert _agents_command(tmp_path, lines, "7") == (0, True)
    if spilling:
        _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["B", "7", "C"]) == ("value", ("7",))


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize(
    "records",
    [
        [(1, {"model": "m"}), (True, {"model": 7})],
        [(1, {"agent": "clean"}), (True, {"model": "m"}), (True, {"model": 7})],
        [(1, {"model": "m"}), (1, {"model": 7}), (True, {"agent": "clean"})],
    ],
)
def test_an_asked_session_equal_in_python_to_an_unasked_one_is_judged_with_it(
    records, spilling, tmp_path, monkeypatch
):
    # `1` and `True` are one session to `agents`, which leaves both out for what either holds. The
    # asked id is judged by what the command shows, whichever of the two holds the bad row.
    lines = [_CLEAN_A, *(_log_line(_request(id_, cost_usd=1, **rest)) for id_, rest in records)]
    shown = tuple(s for s in ("1", "A") if _agents_command(tmp_path, lines, s) == (0, True))
    assert shown == ("A",)
    if spilling:
        _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["1", "A"]) == ("value", ("A",))
    assert _lookup_outcome(lines, ["True", "A"]) == ("value", ("A",))


def _resource_only(model):
    return _log_line(_request(_MISSING, model=model), resource={"session.id": "R"})


@pytest.mark.parametrize("error,form", [(OverflowError, _form_one), (TypeError, _form_two)])
@pytest.mark.parametrize("spilling", [False, True])
def test_an_asked_rows_failure_beside_a_resource_only_failure_leaves_a_alone_in_the_answer(
    spilling, form, error, monkeypatch
):
    # The rows shared by the sessions on the resource are one group, which `agents` leaves out, and
    # that group's failure is no failure of the lookup: B is left out for its own rows and A, named
    # on its records, keeps its place. `error` names which form of B this is.
    if spilling:
        _spilling(monkeypatch)
    lines = [_CLEAN_A, *form("B"), _resource_only("m"), _resource_only(7)]
    assert _lookup_outcome(lines, ["A", "B"]) == ("value", ("A",))


_REJECTED_KEYS = {
    "keys equal in Python": [(1, "m"), (1.0, 7)],
    "keys whose hash collides, then a bad pair": [(-1, "m"), (-2, "m"), (-1, 7)],
    "a key holding NaN": [({"doubleValue": float("nan")}, "m"), ({"doubleValue": float("nan")}, 7)],
}


@pytest.mark.parametrize("name", sorted(_REJECTED_KEYS))
@pytest.mark.parametrize("reverse", [False, True])
def test_rejected_rows_cross_scratch_under_equal_colliding_and_nan_keys(
    reverse, name, tmp_path, monkeypatch
):
    rejected = [
        _log_line(_request("B", run=run, model=model)) for run, model in _REJECTED_KEYS[name]
    ]
    filler = _many_rows(40, session="U")
    lines = [_CLEAN_A]
    for row in rejected[::-1] if reverse else rejected:
        lines += [row, *filler]
    assert _agents_command(tmp_path, lines, "B") == (0, False)
    assert _agents_command(tmp_path, lines, "A") == (0, True)
    _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["A", "B"]) == ("value", ("A",))


# ── Pins: what the session-ordering repair leaves as it is (CP-884, CP-885) ──────────────────────


@pytest.mark.parametrize("session", ["A", 7])
def test_a_cost_too_large_for_a_float_still_stops_the_fold_and_the_batch(session):
    logs = [_log_line(_request("A"), _request(session), _request("C", cost_usd=10**400))]
    outcome = _assert_same_report(logs)
    assert outcome[:2] == ("raised", OverflowError)


def test_a_number_and_text_agent_type_in_one_session_gives_the_fold_and_the_batch_one_report():
    outcome = _assert_same_report([_log_line(_completed("s", 7), _completed("s", "general"))])
    assert outcome[0] == "value", outcome
    assert [(row.session_id, row.agent_type) for row in outcome[1].subagent_rows] == [
        ("s", "general"), ("s", 7),
    ]


# ── The agent-type ordering and the mixed-session summary ────────────────────────────────────────


def _subagent_pairs(types, session="s"):
    """The `(session, agent type)` pairs of the report both reads give for one session's records,
    after asserting the fold and the batch give the same report."""
    outcome = _assert_same_report([_log_line(*[_completed(session, each) for each in types])])
    assert outcome[0] == "value", outcome
    return [(row.session_id, row.agent_type) for row in outcome[1].subagent_rows], outcome[1]


def test_read_report_and_subagent_rows_return_the_same_rows_on_a_mixed_stream(tmp_path):
    lines = [_log_line(_request("s"), _completed("s", 7), _completed("s", "general"),
                       _completed("s", _MISSING), _completed("s", 1.5), _completed("s", True))]
    reader = _group_reader(tmp_path, lines)
    report = stream_usage.read_report(reader)
    batch = stream_usage.subagent_rows(stream_usage.read_log_lines(lines).records)
    assert repr(report.subagent_rows) == repr(batch)
    assert [row.agent_type for row in batch] == [None, "general", True, 1.5, 7]
    _assert_same_report(lines)


def test_rows_within_a_session_come_in_the_cp_895_order():
    pairs, _ = _subagent_pairs([7, "b", _MISSING, 1.5, "a", True, 0, 10])
    assert [repr(agent_type) for _, agent_type in pairs] == [
        "None", "0", "'a'", "'b'", "True", "1.5", "7", "10",
    ]


def test_the_order_of_sessions_is_unchanged_by_the_agent_type_order():
    records = [
        _completed("B", 7), _completed("B", "z"), _completed(3, "y"), _completed(3, 2),
        _completed("A", "b"), _completed("A", 1),
    ]
    pairs = _completed_sessions([_log_line(*records)])
    assert pairs == [("A", "b"), ("A", 1), ("B", "z"), ("B", 7), (3, "y"), (3, 2)]


def test_equal_empty_agent_types_keep_first_read_order():
    first, _ = _subagent_pairs(["x", 0, _MISSING, "", False, 7])
    assert [repr(agent_type) for _, agent_type in first] == ["0", "None", "''", "'x'", "7"]
    second, _ = _subagent_pairs(["x", "", _MISSING, 0, 7])
    assert [repr(agent_type) for _, agent_type in second] == ["''", "None", "0", "'x'", "7"]


def test_seven_and_text_seven_stay_two_rows():
    pairs, _ = _subagent_pairs([7, "7"])
    assert [repr(agent_type) for _, agent_type in pairs] == ["'7'", "7"]


@pytest.mark.parametrize("held", [[1, 1.0, True], [True, 1.0, 1], [1.0, True, 1]])
def test_one_and_one_point_zero_and_true_merge_and_keep_the_first_value(held):
    pairs, report = _subagent_pairs(held + ["general"])
    assert [repr(agent_type) for _, agent_type in pairs] == ["'general'", repr(held[0])]
    assert [row.count for row in report.subagent_rows] == [1, 3]
    assert [row.duration_ms for row in report.subagent_rows] == [1000, 3000]


def _row(session, agent_type):
    return stream_usage.SubagentRow(
        session_id=session, agent_type=agent_type, count=1, duration_ms=0, total_tool_uses=0,
        duration_ms_invalid=0, total_tool_uses_invalid=0,
    )


def test_the_sort_key_is_never_a_grouping_key():
    # Rows that tie on the key but are not natively equal stay separate rows in the report, and
    # the key itself is only an ordering token: it names no row and holds no row's values.
    tied = [_row("s", ""), _row("s", 0), _row("s", None)]
    keys = [_stream_read._subagent_sort_key(row) for row in tied]
    assert keys[0] == keys[1] == keys[2]
    pairs, report = _subagent_pairs(["", 0, _MISSING, "x"])
    assert [row.count for row in report.subagent_rows] == [1, 1, 1, 1]
    ordered = sorted(
        [_row("s", 7), _row("s", "b"), _row("s", None), _row("s", True)],
        key=_stream_read._subagent_sort_key,
    )
    assert [repr(row.agent_type) for row in ordered] == ["None", "'b'", "True", "7"]


def _numeric_types(tmp_path, entries, **options):
    """What an attempt that read `entries` gives as `agent_types_not_used`, as reprs."""
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader, **options) as attempt:
        assert attempt.original().report is not None
        return [repr(value) for value in attempt.agent_types_not_used]


def test_the_summary_names_the_numeric_values_of_every_session_once(tmp_path):
    entries = [[
        _completed("A", 10), _completed("A", "g"), _completed("B", True), _completed("B", ""),
        _completed("C", 1.5), _completed("C", _MISSING), _completed("D", 7), _completed("D", 0),
        _completed("E", 9), _completed("F", 7),
    ]]
    assert _numeric_types(tmp_path, entries) == ["True", "1.5", "7", "9", "10"]


def test_a_value_in_a_mixed_and_a_nonmixed_session_is_named_once(tmp_path):
    entries = [[_completed("A", 7), _completed("A", "g"), _completed("B", 7), _completed("C", 7)]]
    assert _numeric_types(tmp_path, entries) == ["7"]


@pytest.mark.parametrize("a_first", [True, False])
def test_the_first_eligible_representative_wins_in_either_arrival_order(tmp_path, a_first):
    z = [_completed("Z", 1), _completed("Z", "g")]
    y = [_completed("Y", True), _completed("Y", "g")]
    entries = [z + y] if a_first else [y + z]
    assert _numeric_types(tmp_path, entries) == (["1"] if a_first else ["True"])


def test_a_session_made_mixed_by_a_late_text_record_is_reported(tmp_path):
    entries = [[_completed("A", 7)], [_request("B")], [_completed("A", "late")]]
    assert _numeric_types(tmp_path, entries) == ["7"]


def test_empty_session_ids_are_one_session_and_equal_session_ids_are_one_session(tmp_path):
    entries = [[
        _completed(1, 7), _completed(1.0, "x"), _completed(True, 9),
        _completed(_MISSING, 1.5), _completed("", "y"), _completed(0, 3),
    ]]
    assert _numeric_types(tmp_path, entries) == ["1.5", "3", "7", "9"]


def test_the_summary_is_empty_before_a_report_after_close_and_on_an_unread_source(tmp_path):
    entries = [[_request("A"), _completed("A", 7), _completed("A", "general")]]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader) as attempt:
        assert attempt.agent_types_not_used == ()
        assert attempt.original().report is not None
        held = attempt.agent_types_not_used
        assert held == (7,) and isinstance(held, tuple)
    assert attempt.agent_types_not_used == ()
    unreadable = _fake_reader(_FakePath(open_error=PermissionError(13, "Permission denied")))
    with _attempt_over(unreadable) as nothing:
        assert nothing.original().report is None
        assert nothing.agent_types_not_used == ()


def test_the_summary_names_the_numeric_values_of_sessions_that_are_not_mixed(tmp_path):
    entries = [[_completed("A", 7), _completed("B", "general"), _completed("C", 1.5),
                _completed("C", 2)]]
    assert _numeric_types(tmp_path, entries) == ["1.5", "2", "7"]


def test_every_session_is_eligible_for_the_numeric_agent_type_summary(tmp_path):
    mixed = [[_completed("A", 7), _completed("A", "g")]]
    alone = [[_completed("A", 7)]]
    assert _numeric_types(tmp_path, mixed) == _numeric_types(tmp_path, alone) == ["7"]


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


def test_pair_order_equals_the_completed_row_order_under_shuffled_arrival(tmp_path):
    entries = [[
        _completed("B", 7), _completed("A", 9), _completed("A", 7), _completed("B", 7),
        _completed("A", 3), _completed(_MISSING, 2), _completed("B", "g"), _completed("B", 0),
        _completed("B", False), _completed("C", ""),
    ]]
    pairs = _numeric_pairs(tmp_path, entries)
    assert pairs == [
        ("None", "2"), ("'A'", "3"), ("'A'", "7"), ("'A'", "9"), ("'B'", "7"),
    ]
    reversed_entries = [list(reversed(entries[0]))]
    assert _numeric_pairs(tmp_path, reversed_entries) == pairs


@pytest.mark.parametrize("true_first", [True, False])
def test_equal_true_and_one_values_keep_the_first_arriving_representative_in_either_arrival_order(
    tmp_path, true_first
):
    held = [_completed("A", True), _completed("B", 1)]
    entries = [held if true_first else list(reversed(held))]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader) as attempt:
        assert attempt.original().report is not None
        assert [repr(v) for v in attempt.agent_types_not_used] == (
            ["True"] if true_first else ["1"]
        )
        pairs = [(session, repr(value)) for session, value in attempt.agent_type_sessions_not_used]
    assert pairs == [("A", "True"), ("B", "1")]


def test_summaries_are_empty_before_a_report_and_after_close_and_empty_from_a_failed_source(
    tmp_path,
):
    entries = [[_completed("A", 7), _completed("B", "g")]]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader) as attempt:
        assert attempt.agent_type_sessions_not_used == ()
        assert attempt.original().report is not None
        assert attempt.agent_type_sessions_not_used == (("A", 7),)
    assert attempt.agent_type_sessions_not_used == ()
    assert attempt.agent_types_not_used == ()
    unreadable = _fake_reader(_FakePath(open_error=PermissionError(13, "Permission denied")))
    with _attempt_over(unreadable) as nothing:
        assert nothing.original().report is None
        assert nothing.agent_type_sessions_not_used == ()
        assert nothing.agent_types_not_used == ()


def test_a_session_whose_requests_are_left_out_still_supplies_its_completed_agent_notice(
    tmp_path,
):
    entries = [
        _OVERFLOWING_SESSION,
        [_completed("B", 5), _completed("A", 7), _completed("A", "g")],
    ]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader, **_group_options(_stream_read._ModelPolicy.CHECK)) as attempt:
        assert attempt.recover(for_check=True) is not None
        assert attempt.agent_type_sessions_not_used == (("A", 7), ("B", 5))
        assert attempt.agent_types_not_used == (5, 7)


_OVERFLOWING_SESSION = [
    _request("B", cost_usd=1e308),
    _request("B", cost_usd=1e308),
]


def test_a_recovered_report_publishes_the_summary_of_its_own_fold(tmp_path):
    entries = [_OVERFLOWING_SESSION, [_request("A"), _completed("A", 7), _completed("A", "g")]]
    reader = _group_reader(tmp_path, _group_lines(entries))
    options = _group_options(_stream_read._ModelPolicy.CHECK)
    with _attempt_over(reader, **options) as attempt:
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.agent_types_not_used == ()
        recovery = attempt.recover(for_check=True)
        assert recovery is not None
        assert attempt.agent_types_not_used == (7,)
    assert attempt.agent_types_not_used == ()


def test_a_mixed_stream_with_another_session_left_out_still_gives_check_the_complete_summary(
    tmp_path,
):
    # Session B is left out by the recovery; the mixed session is B's own, so the exclusion of
    # B's requests must not take its completed agents out of the summary.
    entries = [
        _OVERFLOWING_SESSION,
        [_completed("B", 5), _completed("B", "g"), _completed("A", 7), _completed("A", "g")],
    ]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader, **_group_options(_stream_read._ModelPolicy.CHECK)) as attempt:
        assert attempt.recover(for_check=True) is not None
        assert attempt.agent_types_not_used == (5, 7)


def test_a_cost_too_large_for_a_float_beside_a_mixed_session_still_stops_with_overflowerror():
    logs = [_log_line(_request("A"), _completed("A", 7), _completed("A", "general"),
                      _request("C", cost_usd=10**400))]
    outcome = _assert_same_report(logs)
    assert outcome[:2] == ("raised", OverflowError)


# ── The session-ordering repair: one key for text and numbers (CP-871–CP-879) ────────────────────


def test_the_session_key_puts_text_before_numbers_and_keeps_every_value():
    shuffled = [10, "B", True, "A", 1.5]
    ordered = sorted(shuffled, key=_stream_read._session_sort_key)
    assert [repr(value) for value in ordered] == ["'A'", "'B'", "True", "1.5", "10"]
    # An integer past a float's range orders by its own value, and neither it nor a float is
    # converted to compare.
    huge = 10**400
    values = [huge, float("inf"), 1e308, -huge, float("-inf"), 0, False]
    assert sorted(values, key=_stream_read._session_sort_key) == [
        float("-inf"), -huge, 0, False, 1e308, huge, float("inf"),
    ]
    assert [type(value) for value in sorted(values, key=_stream_read._session_sort_key)] == [
        float, int, int, bool, float, int, float,
    ]
    # NaN is accepted and promised no place.
    assert len(sorted([float("nan"), "A", 7], key=_stream_read._session_sort_key)) == 3


def _completed_sessions(logs):
    """The subagent lines of the report both reads give, as `(session, agent type)` pairs, after
    asserting the fold and the batch give the same report."""
    outcome = _assert_same_report(logs)
    assert outcome[0] == "value", outcome
    return [(row.session_id, row.agent_type) for row in outcome[1].subagent_rows]


@pytest.mark.parametrize("with_requests", [False, True])
@pytest.mark.parametrize("arrival", [[10, "B", 0, "A", 1.5], [1.5, "A", 0, "B", 10]])
def test_completed_agents_of_mixed_sessions_finish_in_the_stated_order(arrival, with_requests):
    records = [_completed(session) for session in arrival]
    if with_requests:
        records += [_request(session) for session in arrival]
    pairs = _completed_sessions([_log_line(*records)])
    assert [repr(session) for session, _ in pairs] == ["0", "'A'", "'B'", "1.5", "10"]


def test_a_number_beside_a_record_with_no_session_finishes():
    pairs = _completed_sessions([_log_line(_completed(7), _completed(_MISSING))])
    assert [repr(session) for session, _ in pairs] == ["None", "7"]


def test_empty_id_treatment_and_agent_type_order_are_kept():
    records = [
        _completed(_MISSING, "b"), _completed("", "a"), _completed(0, "a"),
        _completed(False, "b"), _completed("A", "a"), _completed(-1, "a"),
    ]
    # No session, empty text, zero and false order as the empty id does: ahead of every session
    # that has one, then by agent type, and equal ones in the order first read.
    pairs = _completed_sessions([_log_line(*records)])
    assert [repr(pair) for pair in pairs] == [
        "('', 'a')", "(0, 'a')", "(None, 'b')", "(False, 'b')", "('A', 'a')", "(-1, 'a')",
    ]
    reversed_pairs = _completed_sessions([_log_line(*records[::-1])])
    assert [repr(pair) for pair in reversed_pairs] == [
        "(0, 'a')", "('', 'a')", "(False, 'b')", "(None, 'b')", "('A', 'a')", "(-1, 'a')",
    ]


@pytest.mark.parametrize(
    "arrival",
    [[10, "B", True, "A", 1.5], [1.5, "A", "B", 10, True], [True, 10, 1.5, "B", "A"]],
)
def test_totals_lines_come_in_the_stated_order(arrival):
    outcome = _assert_same_report([_log_line(*(_request(session) for session in arrival))])
    assert outcome[0] == "value", outcome
    report = outcome[1]
    assert [repr(check.session_id) for check in report.metrics_check] == [
        "'A'", "'B'", "True", "1.5", "10",
    ]
    # Agent rows keep their order: cost highest first, ties in the order first read.
    assert [repr(row.session_id) for row in report.rows] == [repr(s) for s in arrival]


def test_text_seven_and_number_seven_stay_two_sessions():
    outcome = _assert_same_report([_log_line(_request("7"), _request(7), _request("7"))])
    assert outcome[0] == "value", outcome
    rows = {repr(row.session_id): row.request_count for row in outcome[1].rows}
    assert rows == {"'7'": 2, "7": 1}
    assert [repr(check.session_id) for check in outcome[1].metrics_check] == ["'7'", "7"]


@pytest.mark.parametrize("read_in_order", [(1, 1.0, True), (1.0, True, 1), (True, 1, 1.0)])
def test_one_one_point_zero_and_true_stay_one_session(read_in_order):
    first = read_in_order[0]
    logs = [_log_line(*(_request(session) for session in ("A", *read_in_order)))]
    outcome = _assert_same_report(logs)
    assert outcome[0] == "value", outcome
    rows = {repr(row.session_id): (row.request_count, row.cost_usd) for row in outcome[1].rows}
    assert rows == {"'A'": (1, 0.5), repr(first): (3, 1.5)}
    assert repr(outcome[1].metrics_check[-1].session_id) == repr(first)


def test_a_text_metric_does_not_join_a_number_and_a_numeric_metric_does():
    logs = [_log_line(_request("A", cost_usd=0.25), _request(7, cost_usd=0.25))]
    for metric_session, joined in (("7", None), (7, 0.25)):
        report = _assert_same_report(logs, [_metric_line((metric_session, 0.25))])[1]
        by_session = {
            repr(check.session_id): check.metric_cost_usd for check in report.metrics_check
        }
        assert by_session == {"'A'": None, "7": joined}


@pytest.mark.parametrize("spilling", [False, True])
def test_the_lookup_gives_no_partial_answer_on_a_real_failure(spilling, tmp_path, monkeypatch):
    from ka_telemetry import transcript_notes

    if spilling:
        _spilling(monkeypatch)
    lines = [_CLEAN_A, _log_line(_request(7, cost_usd=1)), *_form_one("B")]
    asked = ["A", "B", "7"]
    assert _lookup_over(_LinePort(lines), asked) == ("A", "7")
    # No ask reads nothing; an ask no request names answers no match.
    port = _LinePort(lines)
    assert _lookup_over(port, []) == () and (port.read_paths, port.scratch_allocations) == ([], 0)
    assert _lookup_over(_LinePort(lines), ["absent"]) == ()
    # A read or a scratch that fails raises, and the public lookup answers nothing at all.
    for failing in (
        {"failure": RuntimeError("the read failed")},
        {"scratch_failure": OSError("no scratch")},
    ):
        with pytest.raises((RuntimeError, OSError)):
            _lookup_over(_LinePort(lines, **failing), asked)
        reader = stream_usage.Reader(files=_LinePort(lines, **failing), directory=_STREAM)
        assert transcript_notes.matched_sessions(asked, reader) == ()
    # A stream that is absent, empty or cannot be opened matches nothing.
    reader = _default_reader(tmp_path)
    assert stream_usage.agent_session_matches(("A",), reader) == ()
    _write_stream(tmp_path, [])
    assert stream_usage.agent_session_matches(("A",), reader) == ()
    _write_stream(tmp_path, lines)
    assert stream_usage.agent_session_matches(tuple(asked), reader) == ("A", "7")
    if os.geteuid() != 0:  # root reads a file whatever its mode
        (tmp_path / "logs.jsonl").chmod(0)
        assert transcript_notes.matched_sessions(asked, reader) == ()
        (tmp_path / "logs.jsonl").chmod(0o600)


_SPELLINGS_SHARED = {
    "text 7 left out, number 7 kept": ("7", 7),
    "number 7 left out, text 7 kept": (7, "7"),
    "true left out, text True kept": (True, "True"),
}


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("form", [_form_one, _form_two], ids=["form one", "form two"])
@pytest.mark.parametrize("name", sorted(_SPELLINGS_SHARED))
def test_a_left_out_session_stops_nothing_beside_a_kept_one_of_its_spelling(
    name, form, reverse, spilling, tmp_path, monkeypatch
):
    # A session `agents` leaves out stops nothing, even where a session it keeps goes by the same
    # text: `agents --where` shows the kept one, so the lookup answers with it (CP-881).
    left_out, kept = _SPELLINGS_SHARED[name]
    lines = [_CLEAN_A, *form(left_out), _log_line(_request(kept, cost_usd=1))]
    lines = lines[::-1] if reverse else lines
    spelling = str(kept)
    assert _agents_command(tmp_path, lines, spelling) == (0, True)
    assert _agents_command(tmp_path, lines, "A") == (0, True)
    if spilling:
        _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["A", spelling]) == ("value", ("A", spelling))
    assert _lookup_outcome(lines, [spelling]) == ("value", (spelling,))


@pytest.mark.parametrize("spilling", [False, True])
def test_the_spellings_of_a_left_out_session_stay_out_beside_a_kept_one_of_another(
    spilling, tmp_path, monkeypatch
):
    # `1` and `True` are one session; it is left out, and takes the spelling `1` with it. The text
    # `True` is a session of its own, kept, so `True` keeps its pointer (CP-876, CP-881).
    lines = [
        *_form_one(1), _log_line(_request(True, cost_usd=1)),
        _log_line(_request("True", cost_usd=1)),
    ]
    assert _agents_command(tmp_path, lines, "True") == (0, True)
    assert _agents_command(tmp_path, lines, "1") == (0, False)
    if spilling:
        _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["True", "1"]) == ("value", ("True",))


@pytest.mark.parametrize("session", ["B", 7], ids=["text", "number"])
@pytest.mark.parametrize("spilling", [False, True])
def test_a_too_large_value_in_a_session_left_out_stops_nothing_beside_a_numeric_one(
    session, spilling, tmp_path, monkeypatch
):
    # `agents` leaves the session out for its models, so the value in it stops nothing, and the
    # lookup answers as `agents` shows rather than as it did when the mix itself stopped `agents`.
    lines = [
        _CLEAN_A, _log_line(_request(1.5, cost_usd=1)),
        _log_line(_request(session, model="m", cost_usd=10**400)),
        _log_line(_request(session, model=7, cost_usd=1)),
    ]
    assert _agents_command(tmp_path, lines, "A") == (0, True)
    assert _agents_command(tmp_path, lines, "1.5") == (0, True)
    assert _agents_command(tmp_path, lines, str(session)) == (0, False)
    if spilling:
        _spilling(monkeypatch)
    asked = ["A", str(session), "1.5"]
    assert _lookup_outcome(lines, asked) == ("value", ("A", "1.5"))


def test_a_cleanup_failure_on_a_mixed_stream_gives_no_partial_answer(tmp_path):
    from ka_telemetry import transcript_notes

    lines = [_CLEAN_A, _log_line(_request(7, cost_usd=1)), *_form_one("B")]
    cleanup = _ScratchContext(tmp_path, exit_failure=OSError(errno.EIO, "cleanup refused"))
    with pytest.raises(OSError, match="cleanup refused"):
        _lookup_over(_ScriptedScratchPort(lines, cleanup), ["A", "B", "7"])
    assert cleanup.exited == 1
    cleanup = _ScratchContext(tmp_path, exit_failure=OSError(errno.EIO, "cleanup refused"))
    reader = stream_usage.Reader(files=_ScriptedScratchPort(lines, cleanup), directory=_STREAM)
    assert transcript_notes.matched_sessions(["A", "B", "7"], reader) == ()



# ── The shared request group is judged as `agents` judges it ─────────────────
#
# Every `api_request` record naming no `session.id` on the record itself is one group to `agents`,
# whichever resource names a session for it, and `agents` leaves the whole group out when a row of
# it cannot be built. The lookup leaves out the sessions named only on the resource with it, and
# takes nothing from a session named on its records. Streams here are written through the fake
# port; the oracle for what `agents` shows is the real command in the end-to-end tests.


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


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("one_line", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_stream_one_keeps_a_alone_beside_a_group_agents_leaves_out(
    reverse, one_line, spilling, capsys, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    _assert_survivor_answers(_stream_one(one_line=one_line, reverse=reverse), capsys)


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("one_line", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_stream_two_keeps_a_alone_beside_text_and_number_models(
    reverse, one_line, spilling, capsys, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    _assert_survivor_answers(_stream_two(one_line=one_line, reverse=reverse), capsys)


def test_a_clean_resource_only_session_still_matches(capsys):
    lines = [_CLEAN_A, *_resource_records("R", [_request(_MISSING, model="m", cost_usd=0.5)])]
    asks = {("A", "R"): ("A", "R"), ("R", "A"): ("R", "A"), ("R",): ("R",), ("A",): ("A",)}
    assert _answers(lines, asks, capsys) == {
        ask: (("value", answer), answer) for ask, answer in asks.items()
    }
    two = [
        *_resource_records("R", [_request(_MISSING, agent="x", cost_usd=0.5)]),
        *_resource_records("S", [_request(_MISSING, agent="y", cost_usd=0.5)]),
    ]
    assert _answers(two, {("R", "S"): ()}, capsys)[("R", "S")] == (("value", ("R", "S")), ("R", "S"))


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


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("form", sorted(_bad_group_forms()))
@pytest.mark.parametrize("bad_first", [False, True])
def test_a_rejected_shared_group_removes_every_resource_only_candidate(
    bad_first, form, spilling, capsys, monkeypatch
):
    # R is clean and under another agent than the failing S, so no row of R's own fails: the whole
    # group is left out for S's row, and R, named only on the resource, goes with it.
    if spilling:
        _spilling(monkeypatch)
    clean = _resource_records("R", [_request(_MISSING, agent="x", cost_usd=0.5)])
    bad = _resource_records("S", _bad_group_forms()[form])
    lines = [_CLEAN_A, *(bad + clean if bad_first else clean + bad)]
    asks = {("R",): (), ("A", "R"): ("A",), ("R", "A"): ("A",), ("A",): ("A",), ("S",): ()}
    assert _answers(lines, asks, capsys) == {
        ask: (("value", answer), answer) for ask, answer in asks.items()
    }


@pytest.mark.parametrize("form", ["cost", "model"])
@pytest.mark.parametrize("asked_first", [False, True])
def test_the_failure_split_across_asked_and_unasked_halves_still_rejects_the_group(
    form, asked_first, capsys
):
    # One agent, so R and S share a row, and neither half of it fails alone: the costs are 1e308
    # each, the models text and the number 7. R is asked and S is not.
    first = _request(_MISSING, agent="shared", cost_usd=1e308, model="m")
    second = _request(_MISSING, agent="shared", cost_usd=1e308 if form == "cost" else 1,
                      model="m" if form == "cost" else 7)
    asked_half = _resource_records("R", [first])
    other_half = _resource_records("S", [second])
    lines = [_CLEAN_A, *(asked_half + other_half if asked_first else other_half + asked_half)]
    asks = {("R",): (), ("A", "R"): ("A",), ("A",): ("A",)}
    assert _answers(lines, asks, capsys) == {
        ask: (("value", answer), answer) for ask, answer in asks.items()
    }


def test_a_whole_bad_group_that_is_unasked_removes_nothing_asked_by_record(capsys):
    lines = [_CLEAN_A, *_resource_records("S", _text_and_number(agent="bad"))]
    assert _answers(lines, {("A",): ()}, capsys)[("A",)] == (("value", ("A",)), ("A",))


def test_requests_naming_no_session_anywhere_take_nothing_from_a(capsys):
    for records in (_text_and_number(agent="anon"), _overflowing(agent="anon")):
        lines = [_CLEAN_A, *_resource_records(None, records)]
        assert _answers(lines, {("A",): ()}, capsys)[("A",)] == (("value", ("A",)), ("A",))


def test_a_left_out_for_its_own_costs_stays_left_out_beside_a_bad_group(capsys):
    group = _resource_records("R", _text_and_number(agent="bad"))
    own = [_log_line(_request("A", cost_usd=1e308)), _log_line(_request("A", cost_usd=1e308))]
    assert _answers([*own, *group], {("A",): (), ("A", "R"): ()}, capsys) == {
        ("A",): (("value", ()), ()),
        ("A", "R"): (("value", ()), ()),
    }
    zero = [_log_line(_request("A", cost_usd=0)), *group]
    assert _answers(zero, {("A",): ()}, capsys)[("A",)] == (("value", ("A",)), ("A",))
    numeric = [_log_line(_request(7, cost_usd=0.5)), *group]
    assert _answers(numeric, {("7",): (), ("7", "R"): ()}, capsys) == {
        ("7",): (("value", ("7",)), ("7",)),
        ("7", "R"): (("value", ("7",)), ("7",)),
    }


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
def test_a_failing_record_named_b_and_a_rejected_group_do_not_raise(
    form, spilling, capsys, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    lines = [_CLEAN_A, *_LEFT_OUT_FORMS[form]("B"), *_resource_records("R", _text_and_number())]
    assert _answers(lines, {("A", "B"): ()}, capsys)[("A", "B")] == (("value", ("A",)), ("A",))


def test_the_answer_holds_each_id_once_in_first_asked_order(capsys):
    lines = _stream_two()
    assert _answers(lines, {("R", "A", "R"): ()}, capsys)[("R", "A", "R")] == (
        ("value", ("A",)),
        ("A",),
    )
    clean = [
        _CLEAN_A,
        *_resource_records("R", [_request(_MISSING, agent="x", cost_usd=0.5)]),
        *_resource_records("S", [_request(_MISSING, agent="y", cost_usd=0.5)]),
    ]
    asks = {
        ("S", "R", "S", "A", "R", "nobody"): ("S", "R", "A"),
        ("A", "S", "A"): ("A", "S"),
        ("nobody", "R"): ("R",),
    }
    assert _answers(clean, asks, capsys) == {
        ask: (("value", answer), answer) for ask, answer in asks.items()
    }


_SHARED_KEYS = {
    "keys equal in Python": [(1, "m"), (1.0, 7)],
    "keys whose hash collides, then a bad pair": [(-1, "m"), (-2, "m"), (-1, 7)],
    "a key holding NaN": [
        ({"doubleValue": float("nan")}, "m"), ({"doubleValue": float("nan")}, 7)
    ],
}


@pytest.mark.parametrize("name", sorted(_SHARED_KEYS))
@pytest.mark.parametrize("unasked_late", [False, True])
def test_a_late_incompatible_row_after_eviction_still_rejects_the_group(
    name, unasked_late, capsys, monkeypatch
):
    # The shared rows pass a resident size of 2 before the row that fails reaches an earlier one,
    # so a late record meets a row that was written out; spilt and unspilt answers agree.
    padding_rows = [
        _log_line(_request(_MISSING, agent=f"filler-{n}", cost_usd=0.25),
                  resource={"session.id": "F"})
        for n in range(6)
    ]
    keyed = [
        _log_line(_request(_MISSING, run=run, model=model, cost_usd=1),
                  resource={"session.id": "S" if unasked_late else "R"})
        for run, model in _SHARED_KEYS[name]
    ]
    lines = [_CLEAN_A, keyed[0], *padding_rows, *keyed[1:]]
    clean = _resource_records("R", [_request(_MISSING, agent="x", cost_usd=0.5)])
    asks = {("A",): ("A",), ("A", "R"): ("A",), ("R",): ()}
    unspilt = _answers([*lines, *clean], asks, capsys)
    _spilling(monkeypatch)
    spilt = _answers([*lines, *clean], asks, capsys)
    assert spilt == unspilt
    assert {ask: found[1] for ask, found in spilt.items()} == asks


@pytest.mark.parametrize("form", ["cost", "model"])
def test_a_late_overflowing_or_incompatible_row_crosses_a_spill_from_asked_and_unasked(
    form, capsys, monkeypatch
):
    def late(session):
        first = _request(_MISSING, agent="late", cost_usd=1e308, model="m")
        second = _request(_MISSING, agent="late", cost_usd=1e308 if form == "cost" else 1,
                          model="m" if form == "cost" else 7)
        return first, second

    for second_session in ("R", "S"):
        first, second = late(second_session)
        padding_rows = [
            _log_line(_request(_MISSING, agent=f"filler-{n}", cost_usd=0.25),
                      resource={"session.id": "F"})
            for n in range(6)
        ]
        lines = [
            _CLEAN_A,
            *_resource_records("R", [first]),
            *padding_rows,
            *_resource_records(second_session, [second]),
            *_resource_records("R", [_request(_MISSING, agent="x", cost_usd=0.5)]),
        ]
        asks = {("A",): ("A",), ("A", "R"): ("A",), ("R",): ()}
        unspilt = _answers(lines, asks, capsys)
        _spilling(monkeypatch)
        assert _answers(lines, asks, capsys) == unspilt
        assert {ask: found[1] for ask, found in unspilt.items()} == asks
        monkeypatch.undo()


def test_a_late_cancellation_that_leaves_the_shared_row_valid_does_not_reject(capsys, monkeypatch):
    _spilling(monkeypatch)
    padding_rows = [
        _log_line(_request(_MISSING, agent=f"filler-{n}", cost_usd=0.25),
                  resource={"session.id": "F"})
        for n in range(6)
    ]
    lines = [
        _CLEAN_A,
        *_resource_records("R", [_request(_MISSING, agent="c", cost_usd=1e308, model="m")]),
        *padding_rows,
        *_resource_records("R", [_request(_MISSING, agent="c", cost_usd=-1e308, model="m")]),
    ]
    assert _answers(lines, {("A", "R"): ()}, capsys)[("A", "R")] == (
        ("value", ("A", "R")), ("A", "R")
    )


# ── The shared group's store: its lifecycle and its failures ─────────────────
#
# The complete shared rows live in a store of their own (`shared_rows.db`). A failure of that store
# is a failure of the lookup and not a verdict on the group: the facade raises, the best-effort
# wrapper answers "no match" for the whole call, and nothing is written.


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


@pytest.mark.parametrize("where", _SHARED_STORE_FAILURES)
def test_the_shared_store_failing_to_open_write_read_or_close_aborts_with_no_answer(
    where, capsys, monkeypatch
):
    from ka_telemetry import transcript_notes

    _spilling(monkeypatch)
    _fail_the_shared_store(monkeypatch, where)
    lines = _shared_store_lines()
    with pytest.raises(OSError, match="shared store"):
        _lookup_over(_LinePort(lines), ["A", "R"])
    capsys.readouterr()
    reader = stream_usage.Reader(files=_LinePort(lines), directory=_STREAM)
    assert transcript_notes.matched_sessions(["A", "R"], reader) == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_the_scratch_directory_failing_to_clean_up_aborts_with_no_answer(tmp_path, capsys):
    from ka_telemetry import transcript_notes

    def refusing_cleanup():
        return _ScratchContext(tmp_path, exit_failure=OSError(errno.EIO, "cleanup refused"))

    lines = _shared_store_lines()
    first = refusing_cleanup()
    reader = stream_usage.Reader(files=_ScriptedScratchPort(lines, first), directory=_STREAM)
    with pytest.raises(OSError, match="cleanup refused"):
        stream_usage.agent_session_matches(("A", "R"), reader)
    second = refusing_cleanup()
    reader = stream_usage.Reader(files=_ScriptedScratchPort(lines, second), directory=_STREAM)
    assert transcript_notes.matched_sessions(["A", "R"], reader) == ()
    assert (first.exited, second.exited) == (1, 1)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize("failing_store", ["_ROWS_FILE", "_SHARED_ROWS_FILE"])
def test_every_acquired_store_is_closed_when_an_earlier_close_fails(failing_store, monkeypatch):
    failing = getattr(_stream_read, failing_store)
    closed = []
    for store in (_stream_read._ScratchRowChecks, _stream_read._CostOrder):
        original = store.close

        def recording(self, original=original):
            name = getattr(self, "_file_name", None) or getattr(self, "_name", None)
            closed.append(name)
            original(self)
            if name == failing:
                raise OSError(errno.EIO, "a close refused")

        monkeypatch.setattr(store, "close", recording)
    with pytest.raises(OSError, match="a close refused"):
        _lookup_over(_LinePort(_shared_store_lines()), ["A", "R"])
    reading_past = {
        _stream_read._ROWS_FILE,
        _stream_read._OTHER_ROWS_FILE,
        _stream_read._SESSION_ROWS_FILE,
        _stream_read._VERDICTS_FILE,
        _stream_read._NUMERIC_ROWS_FILE,
        _stream_read._SHARED_ROWS_FILE,
    }
    assert reading_past <= set(closed)
    assert closed.count(_stream_read._SHARED_ROWS_FILE) == 1  # the before-reading fold keeps none


def test_a_failed_read_after_a_valid_a_gives_no_partial_answer(capsys):
    from ka_telemetry import transcript_notes

    port = _LinePort([_CLEAN_A], failure=OSError(errno.EIO, "read failed"))
    reader = stream_usage.Reader(files=port, directory=_STREAM)
    with pytest.raises(OSError, match="read failed"):
        stream_usage.agent_session_matches(("A",), reader)
    assert transcript_notes.matched_sessions(["A"], reader) == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


# ── Task 2 (coverage change): the batch readers, the folds and the report agree on rejections ──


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


# ── Task 3 (coverage change): the attempt's private coverage evidence ───────────────────────────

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


@pytest.mark.parametrize(("outcomes", "expected", "calls"), _DECISION_TABLE)
def test_coverage_follows_the_decision_table_for_every_read_unopenable_uninspectable_and_absent_outcome(  # noqa: E501
    outcomes, expected, calls
):
    coverage, made = _coverage_of(**outcomes)

    assert coverage == expected
    assert made == calls


def test_a_repeated_coverage_query_makes_no_extra_read():
    port = _ScratchPort(
        **{
            "logs.jsonl": _failed(_STATE.UNOPENABLE),
            "metrics.jsonl": _read(_METRICS_WITH_TWO_BAD_LINES),
        }
    )
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        first = attempt.coverage()
        second = attempt.coverage()
        first["files_not_read"].clear()
        third = attempt.coverage()

    assert port.calls == ["logs.jsonl", "metrics.jsonl"]
    assert second == third and second is not third
    assert len(third["files_not_read"]) == 1


def test_an_empty_readable_metrics_file_beside_failed_logs_counts_as_one_file_read():
    coverage, _ = _coverage_of(
        **{"logs.jsonl": _failed(_STATE.UNOPENABLE), "metrics.jsonl": _read([])}
    )

    assert coverage["records_read"] == 0
    assert coverage["files_read"] == 1
    assert coverage["unreadable_records"] == 0
    assert [entry["file"] for entry in coverage["files_not_read"]] == ["logs.jsonl"]


def test_coverage_with_failed_logs_and_absent_metrics_names_both_and_reads_zero_files():
    coverage, _ = _coverage_of(
        **{"logs.jsonl": _failed(_STATE.UNINSPECTABLE, "Permission denied"),
           "metrics.jsonl": _ABSENT_FILE}
    )

    assert coverage["records_read"] == 0
    assert coverage["files_read"] == 0
    assert coverage["files_not_read"][1] == {
        "file": "metrics.jsonl",
        "state": "nothing_received",
        "reason": None,
    }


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


@pytest.mark.parametrize("where", ["read", "close"])
def test_a_file_failing_at_eof_or_close_discards_its_earlier_counts_and_data(where):
    error = OSError(5, "Input/output error")
    failing = _metrics_path_failing(
        read_error=error if where == "read" else None,
        close_error=error if where == "close" else None,
    )
    # Metrics failing beside read logs: the logs count stands, nothing of the metrics file does.
    with _attempt_over(_fake_reader(_logs_path(_GOOD_LOGS), failing)) as attempt:
        attempt.original()
        beside_logs = attempt.coverage()
    # Logs failing beside the failing metrics file: its earlier lines add nothing to the count.
    with _attempt_over(_fake_reader(_UNREADABLE_LOGS, failing_copy := _metrics_path_failing(
        read_error=error if where == "read" else None,
        close_error=error if where == "close" else None,
    ))) as attempt:
        attempt.original()
        beside_failed_logs = attempt.coverage()

    assert beside_logs["files_read"] == 1
    assert beside_logs["files_not_read"] == [_not_read("metrics.jsonl", "unopenable", "Input/output error")]
    assert beside_logs["records_read"] == 2
    assert beside_logs["unreadable_records"] == _ONE_BAD_LOG
    assert beside_failed_logs["files_read"] == 0
    assert beside_failed_logs["records_read"] == 0
    assert beside_failed_logs["unreadable_records"] == 0
    assert failing_copy.opened == 1


def test_read_report_result_and_read_report_still_read_only_logs_when_logs_are_unread_or_absent():
    for outcome in (_failed(_STATE.UNOPENABLE), _ABSENT_FILE):
        for read in (stream_usage.read_report_result, stream_usage.read_report):
            port = _Port(**{"logs.jsonl": outcome})

            read(_reader_over(port))

            assert port.calls == ["logs.jsonl"]


def test_coverage_is_taken_from_the_successful_original_or_recovered_evidence_and_survives_context_exit_as_a_caller_owned_snapshot():  # noqa: E501
    port = _ScratchPort(
        **{
            "logs.jsonl": _read([_log_line(_request("A")), "not json"]),
            "metrics.jsonl": _failed(_STATE.UNOPENABLE),
        }
    )
    with _attempt_over(_reader_over(port)) as attempt:
        assert attempt.coverage() is None  # before any result has settled
        attempt.original()
        snapshot = attempt.coverage()
    assert snapshot["records_read"] == 1
    assert snapshot["unreadable_records"] == 1
    assert attempt.coverage() is None  # the closed attempt holds nothing
    snapshot["files_read"] = 99  # the caller owns what it was given
    assert port.calls == ["logs.jsonl", "metrics.jsonl"]


def test_a_failed_source_gives_no_coverage():
    class Raising(_ScratchPort):
        def read_outcome(self, path):
            raise OSError(5, "Input/output error")

    with _attempt_over(_reader_over(Raising())) as attempt:
        with pytest.raises(OSError):
            attempt.original()
        assert attempt.coverage() is None


def test_whole_source_counts_survive_exclusions_prefix_comparison_and_recovery(tmp_path):
    entries = [[_request("B", cost_usd=1e308), _request("B", cost_usd=1e308)], [_request("A")]]
    lines = [*_group_lines(entries), "not json", '{"body": {"resourceLogs": [5]}}']
    reader = _group_reader(tmp_path, lines)
    (reader.directory / "metrics.jsonl").mkdir()
    option_sets = [
        {},
        {"where": (("session.id", "A"),)},
        {"prefix": "kensai"},
        {"comparison": ("session.id", "A", "B")},
    ]
    for options in option_sets:
        with _attempt_over(reader, **options) as attempt:
            try:
                attempt.original()
            except (OverflowError, ValueError, TypeError):
                assert attempt.recover() is not None
            assert attempt.coverage() == {
                "files_read": 1,
                "records_read": 2,
                "files_not_read": [_not_read("metrics.jsonl", "unopenable", "Is a directory")],
                "unreadable_records": 2,
            }


def test_the_count_only_metrics_fold_counts_shape_defects_as_the_normal_parser_does_without_projecting_costs():  # noqa: E501
    many_sessions = [_metric_line((f"session-{n}", 1.0)) for n in range(50)]
    very_large = [_metric_line(("s", 10**400, "asInt")), _metric_line(("s2", 1e308))]
    defective = [
        json.dumps({"body": {"resourceMetrics": ""}}),
        json.dumps({"body": {"resourceMetrics": [{"scopeMetrics": [5]}]}}),
        "not json",
        '{"body": {}}',
        "[1]",
        "",
    ]
    lines = [*many_sessions, *very_large, *defective]
    # The normal parser cannot take the very large values (it projects each cost to a float), so
    # its count is taken over the lines that hold none of them.
    normal = stream_usage._parse_metric_lines([*many_sessions, *defective])
    port = _ScratchPort(**{"logs.jsonl": _failed(_STATE.UNOPENABLE),
                           "metrics.jsonl": _read(lines)})
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        coverage = attempt.coverage()

    assert coverage["unreadable_records"] == normal.lines.skipped == 5
    assert coverage["records_read"] == len(many_sessions) + len(very_large)
    assert coverage["files_read"] == 1


# ── Whole-coverage change: the source counts the attempt keeps (private) ─────────────────────────


def _two_requests_in_one_line():
    return _log_line(_request("s1"), _request("s1", agent="a2"))


def _coverage_over_directory(directory, **options):
    with _attempt_over(_default_reader(directory), **options) as attempt:
        attempt.original()
        return attempt.coverage()


def test_records_read_counts_non_blank_lines_not_otlp_records(tmp_path):
    # Two requests in one admitted line, a line selecting nothing, blank and whitespace-only
    # lines, a logical separator inside the file, one unreadable line and no final newline.
    admitted = [
        _two_requests_in_one_line(),
        _log_line(_request("s2", **{"event.name": _MISSING})),
        "   \t ",
        "",
        "not json",
        _log_line(_request("s3")),
    ]
    (tmp_path / "logs.jsonl").write_bytes("\r\n".join(admitted).encode())
    (tmp_path / "metrics.jsonl").write_bytes(
        (_metric_line(("s1", 0.5)) + "  \n\n" + "garbage").encode()
    )

    coverage = _coverage_over_directory(tmp_path)

    # Logs: 4 non-blank lines ("not json" among them), 1 unreadable.
    # Metrics: 2 non-blank (the whitespace-only line after the separator is not one), 1 unreadable.
    assert coverage["files_read"] == 2
    assert coverage["unreadable_records"] == 2
    assert coverage["records_read"] == (4 - 1) + (2 - 1)


def test_an_empty_file_counts_as_read_with_zero_records(tmp_path):
    (tmp_path / "logs.jsonl").write_bytes(b"")
    (tmp_path / "metrics.jsonl").write_bytes(b"\n  \n")

    coverage = _coverage_over_directory(tmp_path)

    assert (coverage["files_read"], coverage["records_read"]) == (2, 0)
    assert coverage["unreadable_records"] == 0 and coverage["files_not_read"] == []


def test_source_counts_equal_for_concrete_and_supplied_port_reads(tmp_path):
    logs = [_two_requests_in_one_line(), "", "  ", "not json", _log_line(_request("s2"))]
    metrics = [_metric_line(("s1", 0.5)), "garbage", ""]
    directory = tmp_path / "concrete"
    directory.mkdir()
    (directory / "logs.jsonl").write_bytes("\n".join(logs).encode())
    (directory / "metrics.jsonl").write_bytes("\n".join(metrics).encode())
    port = _ScratchPort(**{"logs.jsonl": _read(logs), "metrics.jsonl": _read(metrics)})

    concrete = _coverage_over_directory(directory)
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        supplied = attempt.coverage()

    assert concrete == supplied
    assert concrete["records_read"] == 2 + 1 and concrete["unreadable_records"] == 2


def test_every_line_unreadable_counts_zero_records(tmp_path):
    (tmp_path / "logs.jsonl").write_bytes(b"not json\n[1]\n{}\n")
    (tmp_path / "metrics.jsonl").write_bytes(b"x\ny\n")

    coverage = _coverage_over_directory(tmp_path)

    assert (coverage["files_read"], coverage["records_read"]) == (2, 0)
    assert coverage["unreadable_records"] == 5


_PUBLISHED_KEYS = ["files_read", "records_read", "files_not_read", "unreadable_records"]


def _failing_everywhere(error):
    return _FakePath(open_error=error, stat_error=None)


def test_coverage_decision_table_gives_complete_observations():
    good = ["\n".join(_GOOD_LOGS).encode() + b"\n"]
    metrics = [("\n".join(_METRICS_WITH_TWO_BAD_LINES)).encode() + b"\n"]
    absent = FileNotFoundError(2, "No such file")
    denied = OSError(13, "Permission denied")
    arrangements = {
        "both read": (
            _FakePath(_FakeHandle(good)),
            _FakePath(_FakeHandle(metrics)),
            (2, 3 - 1 + 3 - 2, [], 1 + 2),
        ),
        "logs read, metrics absent": (
            _FakePath(_FakeHandle(good)),
            _FakePath(open_error=absent, stat_error=absent),
            (1, 2, [("metrics.jsonl", "nothing_received", None)], 1),
        ),
        "logs read, metrics unopenable": (
            _FakePath(_FakeHandle(good)),
            _FakePath(open_error=OSError(21, "Is a directory")),
            (1, 2, [("metrics.jsonl", "unopenable", "Is a directory")], 1),
        ),
        "logs read, metrics uninspectable": (
            _FakePath(_FakeHandle(good)),
            _FakePath(open_error=denied, stat_error=denied),
            (1, 2, [("metrics.jsonl", "uninspectable", "Permission denied")], 1),
        ),
        "logs unopenable, metrics read": (
            _FakePath(open_error=OSError(21, "Is a directory")),
            _FakePath(_FakeHandle(metrics)),
            (1, 1, [("logs.jsonl", "unopenable", "Is a directory")], 2),
        ),
        "logs absent-looking failure, metrics absent": (
            _FakePath(open_error=OSError(21, "Is a directory")),
            _FakePath(open_error=absent, stat_error=absent),
            (
                0,
                0,
                [
                    ("logs.jsonl", "unopenable", "Is a directory"),
                    ("metrics.jsonl", "nothing_received", None),
                ],
                0,
            ),
        ),
        "both unopenable": (
            _FakePath(open_error=OSError(21, "Is a directory")),
            _FakePath(open_error=denied),
            (
                0,
                0,
                [
                    ("logs.jsonl", "unopenable", "Is a directory"),
                    ("metrics.jsonl", "unopenable", "Permission denied"),
                ],
                0,
            ),
        ),
    }
    for name, (logs, metrics_path, (read, records, not_read, unreadable)) in arrangements.items():
        with _attempt_over(_fake_reader(logs, metrics_path)) as attempt:
            attempt.original()
            coverage = attempt.coverage()
        assert list(coverage) == _PUBLISHED_KEYS, name
        assert coverage["files_read"] == read, name
        assert coverage["records_read"] == records, name
        assert [
            (e["file"], e["state"], e["reason"]) for e in coverage["files_not_read"]
        ] == not_read, name
        assert coverage["unreadable_records"] == unreadable, name


class _PresencePort(_ScratchPort):
    """A scratch port that also answers `is_missing` from a script, and counts the questions."""

    def __init__(self, answers, **outcomes):
        super().__init__(**outcomes)
        self._answers = list(answers)
        self.presence_queries = []

    def is_missing(self, path):
        self.presence_queries.append(path.name)
        return self._answers.pop(0)


@pytest.mark.parametrize(
    ("is_missing", "state"), [(True, "nothing_received"), (False, "not_read_without_requests")]
)
def test_absent_logs_never_open_or_parse_metrics(is_missing, state):
    port = _PresencePort([is_missing], **{"logs.jsonl": _ABSENT_FILE})
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        first = attempt.coverage()
        second = attempt.coverage()

    assert port.calls == ["logs.jsonl"]  # metrics.jsonl is never opened or parsed
    assert port.presence_queries == ["metrics.jsonl"]  # one query, however often it is asked
    assert first == second and first is not second
    assert [(e["file"], e["state"]) for e in first["files_not_read"]] == [
        ("logs.jsonl", "nothing_received"),
        ("metrics.jsonl", state),
    ]
    assert first["files_not_read"][0]["reason"] is None
    assert first["files_not_read"][1]["reason"] is None
    assert (first["files_read"], first["records_read"], first["unreadable_records"]) == (0, 0, 0)
    assert "not_read_without_requests" not in {member.value for member in stream_usage.ReadState}


def test_absent_logs_with_an_uninspectable_metrics_path_makes_no_claim():
    uninspectable = _PresencePort([False], **{"logs.jsonl": _ABSENT_FILE})
    with _attempt_over(_reader_over(uninspectable)) as attempt:
        attempt.original()
        coverage = attempt.coverage()
    assert coverage["files_not_read"][1]["state"] == "not_read_without_requests"


@pytest.mark.parametrize("failing", ["logs", "metrics", "both"])
@pytest.mark.parametrize("where", ["open", "read", "close"])
def test_failed_file_adds_no_records_or_unreadable_count(failing, where):
    error = OSError(5, "Input/output error")

    def failing_path(lines):
        if where == "open":
            return _FakePath(open_error=error)
        handle = _FakeHandle(
            ["\n".join(lines).encode() + b"\n"],
            read_error=error if where == "read" else None,
            close_error=error if where == "close" else None,
        )
        return _FakePath(handle)

    logs = failing_path(_GOOD_LOGS) if failing in ("logs", "both") else _logs_path(_GOOD_LOGS)
    metrics = (
        failing_path(_METRICS_WITH_TWO_BAD_LINES)
        if failing in ("metrics", "both")
        else _FakePath(_FakeHandle(["\n".join(_METRICS_WITH_TWO_BAD_LINES).encode() + b"\n"]))
    )
    with _attempt_over(_fake_reader(logs, metrics)) as attempt:
        attempt.original()
        coverage = attempt.coverage()

    read_logs = failing == "metrics"
    read_metrics = failing == "logs"
    assert coverage["files_read"] == int(read_logs) + int(read_metrics)
    expected_records = (2 if read_logs else 0) + (1 if read_metrics else 0)
    expected_unreadable = (1 if read_logs else 0) + (2 if read_metrics else 0)
    assert coverage["records_read"] == expected_records
    assert coverage["unreadable_records"] == expected_unreadable
    for entry in coverage["files_not_read"]:
        assert entry["reason"] == "Input/output error"


def test_a_read_error_then_a_close_error_keeps_the_first_reason():
    first, second = OSError(5, "Input/output error"), OSError(9, "Bad file descriptor")
    handle = _FakeHandle([b"x\n"], read_error=first, close_error=second)
    with _attempt_over(_fake_reader(_logs_path(_GOOD_LOGS), _FakePath(handle))) as attempt:
        attempt.original()
        coverage = attempt.coverage()
    assert coverage["files_not_read"][0]["reason"] == "Input/output error"
    assert (coverage["files_read"], coverage["records_read"]) == (1, 2)


def test_coverage_snapshot_is_caller_owned(tmp_path):
    (tmp_path / "logs.jsonl").write_bytes(("\n".join(_GOOD_LOGS) + "\n").encode())
    (tmp_path / "metrics.jsonl").mkdir()
    with _attempt_over(_default_reader(tmp_path)) as attempt:
        assert attempt.coverage() is None
        attempt.original()
        first = attempt.coverage()
        first["files_not_read"].clear()
        first["files_not_read"].append("changed")
        second = attempt.coverage()
        assert second["files_not_read"][0]["file"] == "metrics.jsonl"
        second["files_not_read"][0]["file"] = "changed"
        third = attempt.coverage()
        assert third["files_not_read"][0]["file"] == "metrics.jsonl"
    assert third["records_read"] == 2 and attempt.coverage() is None


def test_coverage_is_none_after_a_raising_source_call():
    class Raising(_ScratchPort):
        def read_outcome(self, path):
            raise OSError(5, "Input/output error")

    with _attempt_over(_reader_over(Raising())) as attempt:
        with pytest.raises(OSError):
            attempt.original()
        assert attempt.coverage() is None


def test_counts_ignore_filters_prefix_comparison_and_recovery(tmp_path):
    entries = [[_request("B", cost_usd=1e308), _request("B", cost_usd=1e308)], [_request("A")]]
    lines = [*_group_lines(entries), "not json", "", '{"body": {"resourceLogs": [5]}}']
    reader = _group_reader(tmp_path, lines)
    (reader.directory / "metrics.jsonl").mkdir()
    base = None
    for options in (
        {},
        {"where": (("session.id", "nothing"),)},
        {"prefix": "kensai"},
        {"comparison": ("session.id", "A", "B")},
        {
            "where": (("session.id", "A"),), "prefix": "kensai",
            "comparison": ("session.id", "A", "B"),
        },
    ):
        with _attempt_over(reader, **options) as attempt:
            try:
                attempt.original()
            except (OverflowError, ValueError, TypeError):
                assert attempt.recover() is not None
            coverage = attempt.coverage()
        base = base or coverage
        assert coverage == base
    assert base["records_read"] == len(_group_lines(entries))
    assert base["unreadable_records"] == 2


def test_count_only_metrics_read_still_projects_no_costs(tmp_path):
    (tmp_path / "logs.jsonl").mkdir()
    huge = [_metric_line(("s", 10**400, "asInt")), _metric_line(("s2", 1e308)), "not json"]
    (tmp_path / "metrics.jsonl").write_bytes(("\n".join(huge) + "\n").encode())

    coverage = _coverage_over_directory(tmp_path)

    assert (coverage["files_read"], coverage["records_read"]) == (1, 2)
    assert coverage["unreadable_records"] == 1


@pytest.mark.parametrize("logs_state", [_STATE.READ, _STATE.UNOPENABLE, _STATE.UNINSPECTABLE])
def test_coverage_is_none_after_metrics_source_raises_without_reopening_it(logs_state):
    class RaisingMetrics(_ScratchPort):
        def read_outcome(self, path):
            if path.name == "metrics.jsonl":
                self.calls.append(path.name)
                raise OSError(5, "Input/output error")
            return super().read_outcome(path)

    logs = _read(_GOOD_LOGS) if logs_state is _STATE.READ else _failed(logs_state)
    port = RaisingMetrics(**{"logs.jsonl": logs})
    with _attempt_over(_reader_over(port)) as attempt:
        with pytest.raises(OSError):
            attempt.original()
            attempt.coverage()
        assert attempt.coverage() is None
        assert attempt.coverage() is None
        assert port.calls == ["logs.jsonl", "metrics.jsonl"]


@pytest.mark.parametrize(
    ("metrics", "expected_state", "expected_reason"),
    [
        (_ABSENT_FILE, "nothing_received", None),
        (_failed(_STATE.UNOPENABLE, "Is a directory"), "unopenable", "Is a directory"),
        (_failed(_STATE.UNINSPECTABLE, "Input/output error"), "uninspectable", "Input/output error"),
    ],
    ids=["absent-metrics", "unopenable-metrics", "uninspectable-metrics"],
)
def test_uninspectable_logs_and_unread_metrics_keep_separate_reasons_and_zero_counts(
    metrics, expected_state, expected_reason
):
    port = _ScratchPort(
        **{
            "logs.jsonl": _failed(_STATE.UNINSPECTABLE, "Permission denied"),
            "metrics.jsonl": metrics,
        }
    )
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        first = attempt.coverage()
        second = attempt.coverage()

    assert first == second == {
        "files_read": 0,
        "records_read": 0,
        "files_not_read": [
            {"file": "logs.jsonl", "state": "uninspectable", "reason": "Permission denied"},
            {"file": "metrics.jsonl", "state": expected_state, "reason": expected_reason},
        ],
        "unreadable_records": 0,
    }
    assert first is not second
    assert port.calls == ["logs.jsonl", "metrics.jsonl"]
