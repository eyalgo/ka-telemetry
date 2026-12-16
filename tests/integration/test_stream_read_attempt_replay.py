"""Verify stream read attempt replay."""

from __future__ import annotations

from test_stream_read import (
    _FakeHandle,
    _FakePath,
    _REFERENCE_LINES,
    _ScratchContext,
    _ScratchPort,
    _agents_stream,
    _attempt_over,
    _completed,
    _default_reader,
    _fake_reader,
    _inputs,
    _log_line,
    _logs_path,
    _metric_line,
    _outcome,
    _read,
    _reader_over,
    _request,
    _stream_read,
    _watch_scratch,
    _write_stream,
    collision_store,
    errno,
    pytest,
    stream_usage,
)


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
        , bindings=_inputs())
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
        reader, prefix=None, where=(), comparison=None, bindings=_inputs()))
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
