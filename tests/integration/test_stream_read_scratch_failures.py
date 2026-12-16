"""Verify stream read scratch failures."""

from __future__ import annotations

from test_stream_read import (
    _FaultAt,
    _FaultyDatabase,
    _LinePort,
    _STOPPER,
    _STREAM,
    _STRUCTURED_MODELS,
    _WatchedFiles,
    _WatchedFilesOver,
    _log_line,
    _lookup_outcome,
    _lookup_outcome_over,
    _lookup_over,
    _request,
    _rows_costing,
    _spilling,
    _stream_touching_every_store,
    collision_store,
    pytest,
    stream_usage,
)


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
