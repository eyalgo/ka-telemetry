"""Verify stream read file fold."""

from __future__ import annotations

from test_stream_read import (
    _DECODER_FAILURE_LINE,
    _FakeHandle,
    _FakePath,
    _NEEDS_A_NORMAL_USER,
    _UNHASHABLE_ATTRIBUTE_KEY,
    _fail_the_log_decoder_on_the_marker_line,
    _fold_read,
    _inputs,
    _log_line,
    _new_report_fold,
    _request,
    _stream_read,
    collision_store,
    errno,
    pytest,
    stream_usage,
)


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
    , read_state=_inputs().read.states.READ, failed_read_state=_inputs().read._failed_read_state)
    assert skipped.state is stream_usage.ReadState.READ
    assert skipped.fold.ranked_rows() == ()
    report = skipped.fold.report(None, stream_usage.ReadState.NOTHING_RECEIVED, None)
    assert report.skipped_lines == 2
    # A processing error (a list-valued session) is pending until the report asks for it.
    malformed = _log_line(_request({"stringValue": ["s"]})).encode() + b"\n"
    failing = _FakeHandle([malformed, malformed], read_error=failure)
    failed = _stream_read._fold_outcome(stream_usage.Files(), _FakePath(failing), new_fold, read_state=_inputs().read.states.READ, failed_read_state=_inputs().read._failed_read_state)
    assert failed.state is stream_usage.ReadState.UNOPENABLE
    assert failed.reason == "Input/output error"
    assert failed.fold is None
    # With no read failure the original processing error is released by the report, not before.
    clean = _stream_read._fold_outcome(
        stream_usage.Files(), _FakePath(_FakeHandle([malformed, malformed])), new_fold
    , read_state=_inputs().read.states.READ, failed_read_state=_inputs().read._failed_read_state)
    assert clean.state is stream_usage.ReadState.READ
    with pytest.raises(TypeError, match="unhashable"):
        clean.fold.ranked_rows()
    # A parse failure at the decoder seam behaves the same way: released after a clean read,
    # and beaten by a read failure.
    _fail_the_log_decoder_on_the_marker_line(monkeypatch)
    undecodable = _DECODER_FAILURE_LINE.encode() + b"\n"
    parse_clean = _stream_read._fold_outcome(
        stream_usage.Files(), _FakePath(_FakeHandle([undecodable, undecodable])), new_fold
    , read_state=_inputs().read.states.READ, failed_read_state=_inputs().read._failed_read_state)
    assert parse_clean.state is stream_usage.ReadState.READ
    with pytest.raises(RuntimeError, match="the decoder failed"):
        parse_clean.fold.ranked_rows()
    parse_failed = _stream_read._fold_outcome(
        stream_usage.Files(),
        _FakePath(_FakeHandle([undecodable, undecodable], read_error=failure)),
        new_fold,
     read_state=_inputs().read.states.READ, failed_read_state=_inputs().read._failed_read_state)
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
