"""Verify stream read file port."""

from __future__ import annotations

from test_stream_read import (
    Path,
    _FakeHandle,
    _FakePath,
    _RecordingFold,
    _public_fold_read,
    _stream_read,
    collision_store,
    errno,
    pytest,
    stream_usage,
)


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
