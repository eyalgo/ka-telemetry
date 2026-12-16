"""Verify stream read shared store."""

from __future__ import annotations

from test_stream_read import (
    _CLEAN_A,
    _LinePort,
    _SHARED_STORE_FAILURES,
    _STREAM,
    _ScratchContext,
    _ScriptedScratchPort,
    _fail_the_shared_store,
    _lookup_over,
    _shared_store_lines,
    _spilling,
    _stream_read,
    collision_store,
    errno,
    pytest,
    stream_usage,
)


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
