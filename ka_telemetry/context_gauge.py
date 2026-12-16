"""Measure one explicitly selected transcript while keeping coverage independent of usage."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from ka_telemetry import codex_usage, run_usage

_CONTEXT_CLASSES = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


class ContextFormat(str, Enum):
    """The caller's explicit choice of transcript reader."""

    CLAUDE = "claude"
    CODEX = "codex"


class ContextUnavailableReason(str, Enum):
    """Why a context measurement is absent, independently of read completeness."""

    FILE_MISSING = "file_missing"
    FILE_UNREADABLE = "file_unreadable"
    NO_USAGE = "no_usage"
    LATEST_USAGE_MISSING_INPUT = "latest_usage_missing_input"
    MEASUREMENT_UNAVAILABLE = "measurement_unavailable"


def _claude_input(usage: dict | None) -> int | None:
    if usage is None:
        return None
    counts = [usage.get(name) for name in _CONTEXT_CLASSES]
    usable = [count for count in counts if type(count) is int and count >= 0]
    return sum(usable) if usable else None


def current_context(path: Path, files: run_usage.Files) -> int | None:
    """Sum usable input classes of the latest distinct Claude response with usage.

    A recorded zero is measured; no usable input class means no measurement. This scalar
    convenience needs only the supplied port's `read_lines` method.
    """
    latest_usage = None
    for usage, _model, _timestamp in run_usage.usage_records(path, files):
        latest_usage = usage
    return _claude_input(latest_usage)


@dataclass(frozen=True)
class ContextReading:
    """Measurement, read diagnostics and observation-only format and coverage metadata.

    Keyword-only observations stay outside equality to preserve legacy positional readings.
    """

    context_size: int | None
    unreadable_lines: int = 0
    unreadable_transcripts: int = 0
    file_coverage: run_usage.FileCoverage = field(
        default=run_usage.FileCoverage(), kw_only=True, compare=False
    )
    transcript_format: ContextFormat = field(
        default=ContextFormat.CLAUDE, kw_only=True, compare=False
    )
    unavailable_reason: ContextUnavailableReason | None = field(
        default=None, kw_only=True, compare=False
    )


class _Snapshot:
    """Replay a completed read without reaching the filesystem again."""

    def __init__(self, lines: tuple[str, ...]):
        self._lines = lines

    def read_lines(self, path: Path) -> list[str]:
        return list(self._lines)


def _missing_measurement_reason(
    size: int | None, has_usage: bool,
) -> ContextUnavailableReason | None:
    if size is not None:
        return None
    if not has_usage:
        return ContextUnavailableReason.NO_USAGE
    return ContextUnavailableReason.LATEST_USAGE_MISSING_INPUT


def _read_claude(
    path: Path,
    lines: tuple[str, ...],
    size_reader: Callable[[Path, run_usage.Files], int | None] | None,
) -> ContextReading:
    snapshot = _Snapshot(lines)
    counter = run_usage.UnreadableLines()
    records = run_usage.RecordsRead()
    latest_usage = None
    for usage, _model, _timestamp in run_usage.usage_records(
        path, snapshot, unreadable_lines=counter, records_read=records
    ):
        latest_usage = usage
    size = _claude_input(latest_usage)
    reason = _missing_measurement_reason(size, latest_usage is not None)
    if size_reader is not None:
        measured = size_reader(path, snapshot)
        if measured is None and size is not None:
            reason = ContextUnavailableReason.MEASUREMENT_UNAVAILABLE
        elif measured is not None:
            reason = None
        size = measured
    return ContextReading(
        size, counter.count,
        file_coverage=run_usage.FileCoverage(files_read=1, records_read=records.count),
        unavailable_reason=reason,
    )


def read_context(
    path: Path,
    files: run_usage.Files,
    *,
    transcript_format: ContextFormat | str = ContextFormat.CLAUDE,
    size_reader: Callable[[Path, run_usage.Files], int | None] | None = None,
) -> ContextReading:
    """Read once, then return the selected format's measurement or its absence reason.

    Unsupported formats raise ValueError before I/O. The optional legacy Claude callback is
    called once on the same captured bytes. Codex always uses its parser's latest input.
    """
    selected = ContextFormat(transcript_format)
    outcome = files.read_outcome(path)
    if outcome.lines is None:
        return ContextReading(
            context_size=None,
            unreadable_transcripts=0 if outcome.missing else 1,
            file_coverage=run_usage.FileCoverage(
                files_not_read=(run_usage.file_not_read(path, (outcome,)),)
            ),
            transcript_format=selected,
            unavailable_reason=(ContextUnavailableReason.FILE_MISSING if outcome.missing
                                else ContextUnavailableReason.FILE_UNREADABLE),
        )
    if selected is ContextFormat.CLAUDE:
        return _read_claude(path, outcome.lines, size_reader)
    reading = codex_usage.parse_usage(outcome.lines)
    size = codex_usage.latest_request_input(reading)
    return ContextReading(
        size, reading.unreadable_lines,
        file_coverage=run_usage.FileCoverage(files_read=1, records_read=reading.records_read),
        transcript_format=selected,
        unavailable_reason=_missing_measurement_reason(size, bool(reading.usages)),
    )
