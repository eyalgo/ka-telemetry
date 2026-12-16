"""Format selection and availability through the filesystem port."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from unittest.mock import call, create_autospec

import pytest

from ka_telemetry import context_gauge as gauge, run_usage

PATH = Path("transcript.jsonl")


def claude(**usage):
    return json.dumps({"type": "assistant", "message": {"usage": usage}})


def codex(**usage):
    return json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
        "last_token_usage": usage, "total_token_usage": {"input_tokens": 999999},
    }}})


def files_for(*lines, missing=False, reason=""):
    files = create_autospec(run_usage.Files, spec_set=True, instance=True)
    files.read_outcome.return_value = run_usage.TranscriptRead(
        lines=None if missing or reason else tuple(lines), missing=missing, reason=reason,
    )
    return files


def test_format_routes_the_snapshot_once():
    for options in ({}, {"transcript_format": "claude"}):
        files = files_for(claude(input_tokens=2, cache_read_input_tokens=3,
                                 cache_creation_input_tokens=4, output_tokens=999))
        reading = gauge.read_context(PATH, files, **options)
        assert reading.context_size == 9
        assert reading.transcript_format is gauge.ContextFormat.CLAUDE
        assert files.mock_calls == [call.read_outcome(PATH)]
    files = files_for(codex(input_tokens=75), codex(input_tokens=42, cached_input_tokens=600,
                                                  output_tokens=900))
    reading = gauge.read_context(PATH, files, transcript_format="codex")
    assert reading.context_size == 42
    assert reading.transcript_format is gauge.ContextFormat.CODEX
    assert files.mock_calls == [call.read_outcome(PATH)]


@pytest.mark.parametrize("format", ["claude", "codex"])
def test_unknown_measurement_has_a_reason(format):
    event = claude if format == "claude" else codex
    cases = [
        (files_for(missing=True), "file_missing", 0, 0),
        (files_for(reason="Permission denied"), "file_unreadable", 0, 1),
        (files_for('{}'), "no_usage", 1, 0),
        (files_for(event(input_tokens=12), event(output_tokens=9)),
         "latest_usage_missing_input", 2, 0),
    ]
    for files, reason, records, unread in cases:
        reading = gauge.read_context(PATH, files, transcript_format=format)
        assert reading.context_size is None
        assert reading.unavailable_reason is gauge.ContextUnavailableReason(reason)
        assert reading.file_coverage.records_read == records
        assert reading.unreadable_transcripts == unread
        assert files.mock_calls == [call.read_outcome(PATH)]
        if reason == "file_unreadable":
            assert reading.file_coverage.files_not_read[0].reason == "Permission denied"


@pytest.mark.parametrize("format,event", [("claude", claude), ("codex", codex)])
def test_recorded_zero_has_no_unavailable_reason(format, event):
    reading = gauge.read_context(PATH, files_for(event(input_tokens=0)), transcript_format=format)
    assert reading.context_size == 0
    assert reading.unavailable_reason is None
    if format == "claude":
        reading = gauge.read_context(PATH, files_for(claude(cache_creation_input_tokens=0)))
        assert reading.context_size == 0 and reading.unavailable_reason is None


@pytest.mark.parametrize("format,event", [("claude", claude), ("codex", codex)])
def test_trailing_damage_keeps_the_latest_accepted_measurement(format, event):
    reading = gauge.read_context(
        PATH, files_for(event(input_tokens=42), '{}', 'not json'), transcript_format=format,
    )
    assert reading.context_size == 42
    assert reading.unreadable_lines == 1
    assert reading.file_coverage.records_read == 2
    assert reading.file_coverage.files_read == 1
    assert reading.unavailable_reason is None


def test_unsupported_runtime_format_fails_before_reading():
    files = files_for()
    with pytest.raises(ValueError):
        gauge.read_context(PATH, files, transcript_format="auto")
    assert files.mock_calls == []


def test_custom_claude_size_reader_keeps_its_snapshot_contract():
    line = claude(input_tokens=42)
    for result in (123, None):
        files = files_for(line)
        reader = create_autospec(gauge.current_context, spec_set=True, return_value=result)
        reading = gauge.read_context(PATH, files, size_reader=reader)
        assert reading.context_size == result
        assert reader.call_count == 1
        given_path, snapshot = reader.call_args.args
        assert given_path == PATH and snapshot.read_lines(PATH) == [line]
        assert files.mock_calls == [call.read_outcome(PATH)]
        expected = None if result == 123 else gauge.ContextUnavailableReason.MEASUREMENT_UNAVAILABLE
        assert reading.unavailable_reason is expected


@pytest.mark.parametrize("value", [None, -1, True, 1.5, "4"])
def test_unusable_cache_creation_is_not_evidence_for_zero(value):
    reading = gauge.read_context(PATH, files_for(claude(cache_creation_input_tokens=value)))
    assert reading.context_size is None
    assert reading.unavailable_reason is gauge.ContextUnavailableReason.LATEST_USAGE_MISSING_INPUT
    reading = gauge.read_context(
        PATH, files_for(claude(input_tokens=7, cache_creation_input_tokens=value)),
    )
    assert reading.context_size == 7


def test_context_metadata_preserves_positional_construction_and_equality():
    old = gauge.ContextReading(42, 1, 0)
    reading = gauge.ContextReading(
        42, 1, 0, transcript_format=gauge.ContextFormat.CODEX, unavailable_reason=None,
    )
    assert old == reading
    with pytest.raises(dataclasses.FrozenInstanceError):
        reading.transcript_format = gauge.ContextFormat.CLAUDE
