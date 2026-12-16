"""ka_telemetry.codex_usage — the latest-request token usage a Codex transcript records.

WHY THIS EXISTS
    A Codex transcript is JSON lines too, but nothing in it has the shape `run_usage` reads off
    Claude Code's assistant records, so its records are read and validated here and share nothing
    with that reader. Only a `token_count` event's `last_token_usage` is read. The
    `total_token_usage` beside it is Codex's running total, and the six counters are carried as
    recorded: none is summed, derived from another or defaulted to zero.

    The caller supplies the lines. This module opens no file, and a failure raised by the
    caller's own iterable is the caller's: it passes through, never counted as a bad line.

Imports: the standard library alone.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field, fields


@dataclass(frozen=True)
class CodexUsage:
    """The counters of one `token_count` record. `None` is a counter the record did not carry
    (or carried as null), which is a different fact from a recorded zero."""

    input_tokens: int | None
    cached_input_tokens: int | None
    cache_write_input_tokens: int | None
    output_tokens: int | None
    reasoning_output_tokens: int | None
    total_tokens: int | None


@dataclass(frozen=True)
class CodexReading:
    """The accepted usages in input order, repeats kept, and how many lines were unreadable."""

    usages: tuple[CodexUsage, ...]
    unreadable_lines: int
    records_read: int = field(default=0, kw_only=True, compare=False)


class _UnreadableLine(ValueError):
    """A line `parse_usage` counts as unreadable. It never reaches the caller."""


_COUNTER_NAMES = tuple(field.name for field in fields(CodexUsage))


def parse_usage(lines: Iterable[str]) -> CodexReading:
    """Read Codex transcript lines, consuming `lines` once.

    A blank line, an unrelated record and a `token_count` record with no known counter add
    nothing. A line that is not strict JSON, or a record of the wrong shape or holding an invalid
    counter, is counted once as unreadable and the reading goes on."""
    usages: list[CodexUsage] = []
    unreadable_lines = 0
    records_read = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            usage = _usage_of(_decode(line))
        except _UnreadableLine:
            unreadable_lines += 1
            continue
        records_read += 1
        if usage is not None:
            usages.append(usage)
    return CodexReading(
        usages=tuple(usages), unreadable_lines=unreadable_lines, records_read=records_read
    )


def latest_request_input(reading: CodexReading) -> int | None:
    """The latest measured request input: the `input_tokens` of the last usage in `reading`, as
    recorded, or `None` (unknown) when `reading` holds no usage or the last one carries no input
    count, even if an earlier one did. A recorded zero is zero.

    Nothing is added to it and no record is summed: it is the input of one request Codex already
    recorded, so a later record can give a smaller number than an earlier one. It is not a live
    token count, and no claim is made that it matches the context-window percentage Codex shows."""
    if not reading.usages:
        return None
    return reading.usages[-1].input_tokens


def _decode(line: str) -> object:
    """The line's JSON value, when it has one this reader accepts."""
    try:
        return json.loads(line, parse_constant=_refuse_constant)
    # `ValueError` covers malformed text and an integer too long to convert. Some interpreters
    # report nesting beyond the decoder's depth as `RecursionError` instead.
    except (ValueError, RecursionError) as error:
        raise _UnreadableLine("not a line of strict JSON") from error


def _refuse_constant(constant: str) -> object:
    raise _UnreadableLine(f"{constant} is not JSON")


def _usage_of(record: object) -> CodexUsage | None:
    """The usage one decoded record contributes, `None` when it contributes none. A wrong shape or
    a wrong counter makes the whole line unreadable."""
    if not isinstance(record, dict):
        raise _UnreadableLine("a record is not an object")
    if record.get("type") != "event_msg":
        return None
    payload = record.get("payload")
    if not isinstance(payload, dict):
        raise _UnreadableLine("an event_msg payload is not an object")
    if payload.get("type") != "token_count":
        return None
    info = _optional_object(payload, "info")
    if info is None:
        return None
    last_usage = _optional_object(info, "last_token_usage")
    if last_usage is None:
        return None
    counters = {name: _optional_count(last_usage, name) for name in _COUNTER_NAMES}
    if all(count is None for count in counters.values()):
        return None
    return CodexUsage(**counters)


def _optional_object(container: dict, name: str) -> dict | None:
    value = container.get(name)
    if value is not None and not isinstance(value, dict):
        raise _UnreadableLine(f"{name} is not an object")
    return value


def _optional_count(container: dict, name: str) -> int | None:
    value = container.get(name)
    # Exactly `int`: a JSON boolean decodes to `bool`, which `isinstance` would let through.
    if value is not None and (type(value) is not int or value < 0):
        raise _UnreadableLine(f"{name} is not a token count")
    return value
