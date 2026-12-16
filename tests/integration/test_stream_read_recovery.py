"""Verify stream read recovery."""

from __future__ import annotations

from test_stream_read import (
    _BIG,
    _FakeHandle,
    _FakePath,
    _LIST_MODEL,
    _RECOVERY_ENTRIES,
    _RECOVERY_METRICS,
    _RECOVERY_OPTIONS,
    _agents_stream,
    _attempt_over,
    _default_reader,
    _fake_reader,
    _inputs,
    _logs_path,
    _metrics_paths,
    _outcome,
    _pair,
    _recover,
    _rendered,
    _request,
    _stream_lines,
    _stream_read,
    _watch_scratch,
    collision_store,
    errno,
    pytest,
)


@pytest.mark.parametrize(
    "entries",
    [
        [[_request("B", cost_usd=10**400)]],
        [[_request("A", cost_usd=_BIG), _request("B", cost_usd=_BIG)]],
        [[_request("B", model=_LIST_MODEL)], [_request("B", model="m")]],
        [[_request("B", model=7)]],
        [[_request("A", cost_usd=0.25)]],
        [],
    ],
    ids=["lone oversized", "overflow together", "list model", "numeric model", "finite", "empty"],
)
def test_recover_gives_nothing_when_no_session_is_in_class(tmp_path, entries):
    reader = _agents_stream(tmp_path, _stream_lines(entries))
    assert _recover(reader) is None


@pytest.mark.parametrize("options", _RECOVERY_OPTIONS, ids=str)
def test_recover_equals_the_stream_with_the_in_class_requests_removed(tmp_path, options):
    (tmp_path / "full").mkdir()
    (tmp_path / "removed").mkdir()
    full = _agents_stream(tmp_path / "full", _stream_lines(_RECOVERY_ENTRIES), _RECOVERY_METRICS)
    removed = _agents_stream(
        tmp_path / "removed",
        _stream_lines(_RECOVERY_ENTRIES, without={"B", "C", "D"}),
        _RECOVERY_METRICS,
    )
    strict = _stream_read._read_report(
        removed, **{"prefix": None, "where": (), "comparison": None, **options}
    , bindings=_inputs())

    recovery = _recover(full, **options)

    assert repr(recovery.result) == repr(strict)
    selected = {"A": set(), "B": {"B"}}.get(dict(options.get("where", ())).get("session.id"))
    named = {found.session_id for found in recovery.left_out}
    assert named == ({"B", "C", "D"} if selected is None else selected)


def test_recover_excludes_an_unselected_in_class_session_without_naming_it(tmp_path):
    (tmp_path / "full").mkdir()
    (tmp_path / "removed").mkdir()
    entries = [[_request("A", cost_usd=0.25)], *_RECOVERY_ENTRIES[3:4]]
    where = (("session.id", "A"),)
    full = _agents_stream(tmp_path / "full", _stream_lines(entries))
    removed = _agents_stream(tmp_path / "removed", _stream_lines(entries, without={"D"}))

    recovery = _recover(full, where=where)

    assert recovery.left_out == ()
    strict = _stream_read._read_report(removed, prefix=None, where=where, comparison=None, bindings=_inputs())
    assert repr(recovery.result) == repr(strict)


def test_recover_with_an_in_class_session_beside_an_independent_blocker_raises(tmp_path):
    # A model no set can hold fails where the rebuild folds it: recover() raises, no report.
    entries = [_pair("B", cost_usd=_BIG), [_request("X", model=_LIST_MODEL)]]
    reader = _agents_stream(tmp_path, _stream_lines(entries))
    with _attempt_over(reader) as attempt:
        with pytest.raises(TypeError):
            attempt.recover()


def test_recover_leaves_a_blocker_that_only_rendering_meets_to_the_render(tmp_path):
    # Costs of two sessions that overflow only together are met by the total the report prints, so
    # the rebuild hands the report over and printing it raises: a partly valid report is not made.
    together = [_request("P", cost_usd=_BIG), _request("Q", cost_usd=_BIG)]
    entries = [_pair("B", cost_usd=_BIG), together]
    reader = _agents_stream(tmp_path, _stream_lines(entries))
    recovery = _recover(reader)
    assert {found.session_id for found in recovery.left_out} == {"B"}
    with pytest.raises(OverflowError):
        _rendered(recovery.result.report)


@pytest.mark.parametrize("kind", list(_metrics_paths()))
def test_recover_reuses_the_original_metrics_outcome(kind):
    metrics = _metrics_paths()[kind]()
    logs = _logs_path(_stream_lines([[_request("A", cost_usd=0.5)], _pair("B", cost_usd=_BIG)]))
    with _attempt_over(_fake_reader(logs, metrics)) as attempt:
        _outcome(attempt.original)
        recovery = attempt.recover()
        first = attempt.metrics()
        assert recovery.result.report.metrics_state is first.state
        assert attempt.metrics() is first
    assert metrics.opened == 1
    assert (recovery.result.report.metrics_check is not None) == (kind in {"read", "absent"})


def test_scratch_is_removed_when_recovery_raises_returns_or_finds_nothing(tmp_path, monkeypatch):
    made = _watch_scratch(monkeypatch)
    blocked = _agents_stream(
        tmp_path, _stream_lines([_pair("B", cost_usd=_BIG), [_request("X", model=_LIST_MODEL)]])
    )
    with pytest.raises(TypeError):
        _recover(blocked)
    assert not made[-1].exists()

    recoverable = _agents_stream(tmp_path, _stream_lines([_pair("B", cost_usd=_BIG)]))
    assert _recover(recoverable) is not None
    assert not made[-1].exists()

    finite = _agents_stream(tmp_path, _stream_lines([[_request("A", cost_usd=0.5)]]))
    assert _recover(finite) is None
    assert not made[-1].exists()
    assert len(made) == 3


def test_no_report_sized_state_outlives_the_context(tmp_path):
    import gc
    import weakref

    reader = _agents_stream(tmp_path, _stream_lines([[_request("A")], _pair("B", cost_usd=_BIG)]))
    with _attempt_over(reader) as attempt:
        _outcome(attempt.original)
        recovery = attempt.recover()
        fold = weakref.ref(attempt._logs.fold)
        metrics = weakref.ref(attempt.metrics())
    gc.collect()
    assert (attempt._reader, attempt._logs, attempt._metrics) == (None, None, None)
    assert fold() is None and metrics() is None
    assert recovery.result.report is not None  # what the caller was given is the caller's


def test_recover_after_a_failed_source_read_does_not_exist(tmp_path):
    cases = [
        _FakePath(open_error=PermissionError(13, "Permission denied")),
        _FakePath(_FakeHandle([b"{}\n"], read_error=OSError(errno.EIO, "io"))),
        _FakePath(_FakeHandle([b"{}\n"], close_error=OSError(errno.EIO, "closed"))),
    ]
    for path in cases:
        assert _recover(_fake_reader(path)) is None
    assert _recover(_default_reader(tmp_path / "nowhere")) is None
