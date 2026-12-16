"""A report attempt uses supplied replay storage and preserves failure ordering."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import call, create_autospec

import pytest

from ka_telemetry import _stream_read, stream_usage


def attempt_with_storage():
    files = create_autospec(stream_usage.Files, spec_set=True, instance=True)
    files.read_outcome.return_value = stream_usage.ReadOutcome(
        state=stream_usage.ReadState.READ, lines=("{}",),
    )
    reader = stream_usage.Reader(files=files, directory=Path("stream"))
    storage = create_autospec(_stream_read._Replay, spec_set=True, instance=True)
    writer = create_autospec(_stream_read._ReplayWriter, spec_set=True, instance=True)
    storage.writer.return_value = writer
    attempt = _stream_read._AgentsAttempt(
        reader, replay=storage, prefix=None, where=(), comparison=None,
        bindings=reader._inputs,
    )
    return attempt, files, storage, writer


def test_attempt_captures_once_through_supplied_storage():
    attempt, files, storage, writer = attempt_with_storage()

    first = attempt.original()
    second = attempt.original()

    assert first == second
    assert first.state is stream_usage.ReadState.READ
    assert first.report.rows == ()
    assert files.mock_calls == [
        call.read_outcome(Path("stream/logs.jsonl")),
        call.read_outcome(Path("stream/metrics.jsonl")),
    ]
    assert storage.mock_calls == [call.writer(), call.writer().write("{}"), call.writer().close()]
    assert writer.mock_calls == [call.write("{}"), call.close()]


def test_attempt_replays_supplied_lines_without_opening_a_path():
    attempt, files, storage, writer = attempt_with_storage()
    lines = ("first", "", "line\ninside", "\ud800")
    storage.lines.return_value = iter(lines)

    assert tuple(attempt.replay()) == lines
    assert storage.mock_calls == [call.lines()]
    assert files.mock_calls == []
    assert writer.mock_calls == []


def test_capture_failure_is_raised_after_the_source_read_and_writer_close():
    attempt, files, storage, writer = attempt_with_storage()
    failure = OSError("scratch write failed")
    writer.write.side_effect = failure

    with pytest.raises(OSError) as caught:
        attempt.original()

    assert caught.value is failure
    assert files.mock_calls == [call.read_outcome(Path("stream/logs.jsonl"))]
    assert writer.mock_calls == [call.write("{}"), call.close()]


def test_source_failure_still_closes_the_replay_writer():
    attempt, files, storage, writer = attempt_with_storage()
    failure = RuntimeError("source read failed")
    files.read_outcome.side_effect = failure

    with pytest.raises(RuntimeError) as caught:
        attempt.original()

    assert caught.value is failure
    assert writer.mock_calls == [call.close()]


def test_replay_failure_propagates_from_supplied_storage():
    attempt, files, storage, writer = attempt_with_storage()
    failure = OSError("scratch read failed")
    storage.lines.side_effect = failure

    with pytest.raises(OSError) as caught:
        tuple(attempt.replay())

    assert caught.value is failure
    assert storage.mock_calls == [call.lines()]
    assert files.mock_calls == []
    assert writer.mock_calls == []
