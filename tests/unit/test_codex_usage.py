"""Tests for `ka_telemetry.codex_usage` — the latest-request usage a Codex transcript records.

Every fixture is synthetic and in memory: no test reads a file, and none holds a line copied from
a real transcript.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator

import pytest

from ka_telemetry.codex_usage import CodexReading, CodexUsage, latest_request_input, parse_usage

COUNTERS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)


def _line(record: object) -> str:
    return json.dumps(record) + "\n"


def _token_count(info: object) -> str:
    return _line({"type": "event_msg", "payload": {"type": "token_count", "info": info}})


def _last(usage: object) -> str:
    return _token_count({"last_token_usage": usage})


def _usage(**counters: int) -> CodexUsage:
    return CodexUsage(**{name: counters.get(name) for name in COUNTERS})


GOOD_LINE = _last({"input_tokens": 7})
GOOD_USAGE = _usage(input_tokens=7)


def test_extracts_latest_request_fields():
    last = {
        "input_tokens": 1000,
        "cached_input_tokens": 900,
        "cache_write_input_tokens": 50,
        "output_tokens": 30,
        "reasoning_output_tokens": 20,
        # Deliberately not the sum of anything above: a counter is carried, never reconciled.
        "total_tokens": 1234,
    }
    total = {name: 5_000_000 + index for index, name in enumerate(COUNTERS)}
    line = _token_count(
        {"total_token_usage": total, "last_token_usage": last, "model_context_window": 272000}
    )

    assert parse_usage([line]) == CodexReading(usages=(CodexUsage(**last),), unreadable_lines=0)


def test_preserves_order_and_repeated_usage():
    first = _last({"input_tokens": 1, "total_tokens": 2})
    second = _last({"input_tokens": 3, "total_tokens": 4})

    reading = parse_usage([second, first, first, second])

    one = _usage(input_tokens=1, total_tokens=2)
    two = _usage(input_tokens=3, total_tokens=4)
    assert reading == CodexReading(usages=(two, one, one, two), unreadable_lines=0)


def test_keeps_unknown_counters_distinct_from_zero():
    line = _last({"input_tokens": 0, "output_tokens": 12, "total_tokens": None})

    (usage,) = parse_usage([line]).usages

    assert usage == CodexUsage(
        input_tokens=0,
        cached_input_tokens=None,
        cache_write_input_tokens=None,
        output_tokens=12,
        reasoning_output_tokens=None,
        total_tokens=None,
    )


def test_admits_a_record_whose_only_known_counter_is_zero():
    assert parse_usage([_last({"cached_input_tokens": 0})]).usages == (
        _usage(cached_input_tokens=0),
    )


def test_ignores_unknown_fields_whatever_they_hold():
    line = _token_count(
        {"last_token_usage": {"input_tokens": 7, "new_tokens": -1}, "total_token_usage": "junk"}
    )

    assert parse_usage([line]) == CodexReading(usages=(GOOD_USAGE,), unreadable_lines=0)


def test_reads_only_last_token_usage_whatever_surrounds_it():
    # CP-1059 takes usage solely from `last_token_usage`, and CP-1062 lets no unknown field affect
    # extraction: fields at the record and payload levels, and a cumulative total whose own
    # counters would be invalid, neither reject the record nor change what it gives.
    line = _line(
        {
            "timestamp": "2026-12-05T00:00:00.000Z",
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "rate_limits": {"primary": None},
                "info": {
                    "total_token_usage": {"input_tokens": -1, "total_tokens": "x"},
                    "last_token_usage": {"input_tokens": 7},
                },
            },
        }
    )

    assert parse_usage([line]) == CodexReading(usages=(GOOD_USAGE,), unreadable_lines=0)


@pytest.mark.parametrize(
    "lines",
    [
        [],
        [""],
        ["\n", "  \t \r\n"],
        [_line({"type": "assistant", "message": {"usage": {"input_tokens": 9}}})],
        [_line({})],
        [_line({"type": "response_item", "payload": {"type": "token_count"}})],
        [_line({"type": "response_item"})],
        [_line({"type": "event_msg", "payload": {}})],
        [
            _line(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "agent_message",
                        "info": {"last_token_usage": {"input_tokens": 9}},
                    },
                }
            )
        ],
        [_line({"type": "event_msg", "payload": {"type": "token_count"}})],
        [_token_count(None)],
        [_token_count({})],
        [_token_count({"total_token_usage": {"input_tokens": 9}})],
        [_last(None)],
        [_last({})],
        [_last({"model_context_window": 272000})],
        [_last({name: None for name in COUNTERS})],
    ],
)
def test_ignores_records_without_usage(lines):
    assert parse_usage(lines) == CodexReading(usages=(), unreadable_lines=0)


WRONG_SHAPED_LINES = [
    _line(1),
    _line("event_msg"),
    _line(True),
    _line(None),
    _line([]),
    _line([{"type": "event_msg"}]),
    _line({"type": "event_msg"}),
    *(_line({"type": "event_msg", "payload": bad}) for bad in (None, [], "token_count", 0)),
    *(_token_count(bad) for bad in ([], "", 0, False, [1], "info")),
    *(_last(bad) for bad in ([], "", 0, False, [1], "usage")),
]


@pytest.mark.parametrize("bad_line", WRONG_SHAPED_LINES)
def test_counts_bad_shapes_once_and_recovers(bad_line):
    reading = parse_usage([GOOD_LINE, bad_line, GOOD_LINE])

    assert reading == CodexReading(usages=(GOOD_USAGE, GOOD_USAGE), unreadable_lines=1)


def test_counts_every_unreadable_line():
    reading = parse_usage([_line(1), GOOD_LINE, "{\n", _last({"input_tokens": -1})])

    assert reading == CodexReading(usages=(GOOD_USAGE,), unreadable_lines=3)


@pytest.mark.parametrize("name", COUNTERS)
@pytest.mark.parametrize("value", [-1, True, False, 1.0, 1.5, "3", "", [], [1], {}, {"a": 1}])
def test_rejects_invalid_token_values(name, value):
    other = next(counter for counter in COUNTERS if counter != name)
    bad_line = _last({other: 5, name: value})

    reading = parse_usage([bad_line, GOOD_LINE])

    assert reading == CodexReading(usages=(GOOD_USAGE,), unreadable_lines=1)


def test_counts_a_record_with_several_invalid_values_once():
    reading = parse_usage([_last({"input_tokens": -1, "output_tokens": "x"})])

    assert reading == CodexReading(usages=(), unreadable_lines=1)


@pytest.mark.parametrize(
    "bad_line",
    [
        "not json\n",
        '{"type": "event_msg",}\n',
        GOOD_LINE.strip() + GOOD_LINE,
        "NaN\n",
        '{"type": "other", "value": NaN}\n',
        '{"type": "other", "value": Infinity}\n',
        '{"type": "other", "value": -Infinity}\n',
        GOOD_LINE.replace("7", "NaN"),
        # Longer than the interpreter converts to an integer.
        GOOD_LINE.replace("7", "7" * 10_000),
        # Nested deeper than the decoder can follow.
        "[" * 100_000 + "\n",
    ],
    ids=[
        "text",
        "trailing-comma",
        "two-objects",
        "bare-nan",
        "nan",
        "infinity",
        "negative-infinity",
        "nan-counter",
        "oversized-integer",
        "too-deeply-nested",
    ],
)
def test_rejects_nonstandard_json_and_partial_lines(bad_line):
    reading = parse_usage([GOOD_LINE, bad_line, GOOD_LINE])

    assert reading == CodexReading(usages=(GOOD_USAGE, GOOD_USAGE), unreadable_lines=1)


def test_a_truncated_last_line_keeps_the_usage_before_it():
    truncated = GOOD_LINE[: len(GOOD_LINE) // 2]

    reading = parse_usage([GOOD_LINE, truncated])

    assert reading == CodexReading(usages=(GOOD_USAGE,), unreadable_lines=1)


def test_a_complete_last_object_needs_no_newline():
    reading = parse_usage([GOOD_LINE, GOOD_LINE.rstrip("\n")])

    assert reading == CodexReading(usages=(GOOD_USAGE, GOOD_USAGE), unreadable_lines=0)


def test_consumes_one_pass_input():
    def lines() -> Iterator[str]:
        yield GOOD_LINE
        yield "{\n"
        yield GOOD_LINE

    assert parse_usage(lines()) == CodexReading(
        usages=(GOOD_USAGE, GOOD_USAGE), unreadable_lines=1
    )


class _SourceFailure(Exception):
    pass


@pytest.mark.parametrize(
    "failure",
    [
        _SourceFailure("source broke"),
        # The kinds a decoder raises too: from the caller's iterator they are not a bad line.
        ValueError("source broke"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
        RecursionError("source broke"),
        OSError("source broke"),
    ],
    ids=lambda failure: type(failure).__name__,
)
def test_propagates_iteration_failure_unchanged(failure):
    def lines() -> Iterator[str]:
        yield GOOD_LINE
        raise failure

    with pytest.raises(type(failure)) as caught:
        parse_usage(lines())

    assert caught.value is failure


def test_returns_immutable_readings():
    reading = parse_usage([GOOD_LINE])

    assert isinstance(reading.usages, tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        reading.unreadable_lines = 1
    with pytest.raises(dataclasses.FrozenInstanceError):
        reading.usages = ()
    with pytest.raises(dataclasses.FrozenInstanceError):
        reading.usages[0].input_tokens = 1


# --- latest_request_input: the input of the last record the parser returned --------------------


def _reading(*usages: CodexUsage, unreadable_lines: int = 0) -> CodexReading:
    return CodexReading(usages=tuple(usages), unreadable_lines=unreadable_lines)


def test_measures_the_latest_accepted_record():
    reading = _reading(_usage(input_tokens=10), _usage(input_tokens=30), _usage(input_tokens=20))

    assert latest_request_input(reading) == 20


def test_reads_input_alone_without_arithmetic():
    # The cumulative total Codex keeps beside the latest request is never part of the reading, so
    # the only way to a wrong answer is arithmetic over the latest request's own counters.
    line = _token_count(
        {
            "total_token_usage": {"input_tokens": 900000},
            "last_token_usage": {
                "input_tokens": 100000,
                "cached_input_tokens": 80000,
                "cache_write_input_tokens": 1000,
                "output_tokens": 500,
                "reasoning_output_tokens": 200,
                "total_tokens": 101700,
            },
        }
    )

    assert latest_request_input(parse_usage([line])) == 100000


@pytest.mark.parametrize(
    "lines",
    [
        [],
        ["\n", "   \n"],
        [_line({"type": "session_meta"}), _token_count(None), _last({})],
        ["{not json\n", _line([1, 2])],
    ],
)
def test_an_empty_reading_is_unavailable(lines):
    reading = parse_usage(lines)

    assert reading.usages == ()
    assert latest_request_input(reading) is None


def test_a_recorded_zero_is_zero():
    measurement = latest_request_input(_reading(_usage(input_tokens=5000), _usage(input_tokens=0)))

    assert measurement == 0
    assert measurement is not None


@pytest.mark.parametrize(
    "latest", [{"output_tokens": 3}, {"input_tokens": None, "output_tokens": 3}]
)
def test_an_unknown_latest_input_is_unavailable_not_the_older_count(latest):
    # Missing and explicit null are two spellings of "not carried"; both give `None`, never 5000.
    reading = parse_usage([_last({"input_tokens": 5000}), _last(latest)])

    assert latest_request_input(reading) is None


def test_unknown_input_on_a_record_accepted_for_another_counter():
    reading = parse_usage([_last({"input_tokens": 5000}), _last({"output_tokens": 7})])

    assert len(reading.usages) == 2
    assert reading.usages[-1].input_tokens is None
    assert latest_request_input(reading) is None


def test_repeated_records_do_not_accumulate():
    repeated = _usage(input_tokens=4200, output_tokens=10)

    assert latest_request_input(_reading(repeated, repeated, repeated)) == 4200


def test_a_later_smaller_input_replaces_the_larger():
    reading = _reading(_usage(input_tokens=120000), _usage(input_tokens=40000))

    assert latest_request_input(reading) == 40000


def test_a_malformed_trailing_line_keeps_the_last_accepted_input():
    reading = parse_usage([_last({"input_tokens": 7000}), '{"type": "event_msg", "pay'])

    assert reading.unreadable_lines == 1
    assert latest_request_input(reading) == 7000


def test_reads_a_reading_the_parser_returned():
    lines = [
        _line({"type": "session_meta", "payload": {}}),
        _last({"input_tokens": 100000, "cached_input_tokens": 80000}),
        _line({"type": "event_msg", "payload": {"type": "agent_message", "message": "hi"}}),
        _token_count(None),
        _line({"type": "response_item", "payload": {}}),
    ]

    assert latest_request_input(parse_usage(lines)) == 100000


def test_the_measurement_leaves_the_reading_as_it_was():
    reading = _reading(_usage(input_tokens=1), _usage(input_tokens=2), unreadable_lines=3)
    before = dataclasses.replace(reading)

    latest_request_input(reading)

    assert reading == before


@pytest.mark.parametrize("counter", COUNTERS[1:])
def test_a_latest_record_with_only_another_zero_count_makes_input_unknown(counter):
    reading = parse_usage([_last({"input_tokens": 7000}), _last({counter: 0})])

    assert len(reading.usages) == 2
    assert reading.unreadable_lines == 0
    assert latest_request_input(reading) is None


@pytest.mark.parametrize(
    ("trailing_line", "unreadable_lines"),
    [
        pytest.param(_last({}), 0, id="empty-counters"),
        pytest.param(_last({name: None for name in COUNTERS}), 0, id="all-null"),
        pytest.param(
            _token_count({"total_token_usage": {"input_tokens": 900000}}),
            0,
            id="cumulative-only",
        ),
        pytest.param(_last({"input_tokens": -1}), 1, id="negative-input"),
        pytest.param(_last({"input_tokens": True}), 1, id="boolean-input"),
        pytest.param(
            _last({"input_tokens": 9000, "output_tokens": -1}),
            1,
            id="invalid-other-counter",
        ),
        pytest.param(_last([]), 1, id="wrong-shape"),
    ],
)
def test_a_trailing_record_not_accepted_keeps_the_latest_input(trailing_line, unreadable_lines):
    reading = parse_usage([_last({"input_tokens": 7000}), trailing_line])

    assert reading.usages == (_usage(input_tokens=7000),)
    assert reading.unreadable_lines == unreadable_lines
    assert latest_request_input(reading) == 7000


def test_records_read_includes_valid_objects_without_usage():
    reading = parse_usage([
        _line({"type": "session_meta", "payload": {}}),
        _token_count({}), GOOD_LINE, GOOD_LINE,
    ])
    assert reading.records_read == 4
    assert reading.usages == (GOOD_USAGE, GOOD_USAGE)
    assert reading.unreadable_lines == 0


def test_records_read_excludes_blank_and_rejected_lines():
    reading = parse_usage([
        "\n", "  ", _line([]), _token_count({"last_token_usage": []}), "not json", GOOD_LINE,
    ])
    assert reading.records_read == 1
    assert reading.unreadable_lines == 3
    assert latest_request_input(reading) == 7


def test_coverage_is_keyword_only_observation_outside_equality():
    old = CodexReading((GOOD_USAGE,), 0)
    assert old == CodexReading((GOOD_USAGE,), 0, records_read=42)
    with pytest.raises(TypeError):
        CodexReading((GOOD_USAGE,), 0, 42)
