"""Verify stream read attempt modes."""

from __future__ import annotations

from test_stream_read import (
    _BIG,
    _FakeHandle,
    _FakePath,
    _MODES,
    _RECOVERING_MODES,
    _RECOVERY_ENTRIES,
    _REFERENCE_LINES,
    _SIDES,
    _agents_stream,
    _attempt_over,
    _compare_a,
    _fake_reader,
    _logs_path,
    _metric_line,
    _outcome,
    _overflowing_sides,
    _pair,
    _request,
    _stream_lines,
    _stream_read,
    collision_store,
    pytest,
)


def test_original_with_no_mode_is_what_it_was(tmp_path):
    reader = _agents_stream(tmp_path, _REFERENCE_LINES, [_metric_line(("s1", 0.875))])
    with _attempt_over(reader, comparison=("session.id", "s1", "s2")) as attempt:
        no_mode = attempt.original()
        assert repr(attempt.original(totals_mode="strict")) == repr(no_mode)
    (tmp_path / "o").mkdir()
    overflowing = _agents_stream(tmp_path / "o", _stream_lines(_overflowing_sides()))
    with _attempt_over(overflowing, comparison=_SIDES) as attempt:
        with pytest.raises(OverflowError):
            attempt.original()
        with pytest.raises(OverflowError):
            attempt.original(totals_mode="strict")
    for entries in (_RECOVERY_ENTRIES, [[_request("A", cost_usd=0.25)]]):
        (tmp_path / f"r{len(entries)}").mkdir()
        reader = _agents_stream(tmp_path / f"r{len(entries)}", _stream_lines(entries))
        with _attempt_over(reader) as attempt:
            _outcome(attempt.original)
            first = attempt.recover()
            second = attempt.recover(totals_mode="strict")
        assert repr(first) == repr(second)


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_original_in_a_recovering_mode_finishes_on_an_overflowing_total(tmp_path, mode):
    reader = _agents_stream(tmp_path, _stream_lines(_overflowing_sides()))
    with _attempt_over(reader, comparison=_SIDES) as attempt:
        result = attempt.original(totals_mode=mode)
    x = _compare_a(result)
    assert x.totals.cost_usd is None and x.mean_cost_per_run is None
    assert x.totals.input_tokens == 20
    assert result.report.compare.diff is None and result.report.compare.ratio is None
    assert result.report.compare.b.totals.cost_usd == 0.25


def test_original_in_json_mode_keeps_an_integer_total_the_text_cannot_print(tmp_path):
    tall = 10**308
    lines = _stream_lines(
        [[_request("A", agent="x", cost_usd=tall)], [_request("B", agent="x", cost_usd=tall)]]
    )
    reader = _agents_stream(tmp_path, lines)
    with _attempt_over(reader, comparison=_SIDES) as attempt:
        assert _compare_a(attempt.original(totals_mode="json")).totals.cost_usd == 2 * tall
        assert _compare_a(attempt.original(totals_mode="text")).totals.cost_usd is None


def test_original_can_be_called_again_in_a_mode_after_a_strict_failure():
    logs = _logs_path(_stream_lines(_overflowing_sides()))
    metrics = _FakePath(_FakeHandle([_metric_line(("A", 0.5)).encode() + b"\n"]))
    with _attempt_over(_fake_reader(logs, metrics), comparison=_SIDES) as attempt:
        with pytest.raises(OverflowError):
            attempt.original()
        held = attempt.metrics()
        report = attempt.original(totals_mode="text").report
        assert attempt.metrics() is held
        assert report.metrics_state is held.state
        again = attempt.original(totals_mode="text")
        assert repr(again) == repr(attempt.original(totals_mode="text"))
    assert (logs.opened, metrics.opened) == (1, 1)
    assert report.compare.a.totals.cost_usd is None


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_a_mode_after_a_strict_failure_gives_what_a_first_call_in_it_gives(mode):
    # The plan: `original(totals_mode=...)` after a strict `original()` has failed, on the same
    # attempt, "gives the same report a first call would" — a first call on a fresh attempt.
    def attempt_over_the_stream():
        logs = _logs_path(_stream_lines(_overflowing_sides()))
        metrics = _FakePath(_FakeHandle([_metric_line(("A", 0.5)).encode() + b"\n"]))
        return _attempt_over(_fake_reader(logs, metrics), comparison=_SIDES)

    with attempt_over_the_stream() as attempt:
        first = attempt.original(totals_mode=mode)
    with attempt_over_the_stream() as attempt:
        with pytest.raises(OverflowError):
            attempt.original()
        after_failure = attempt.original(totals_mode=mode)
    assert repr(after_failure) == repr(first)
    assert after_failure.report.compare.a.totals.cost_usd is None


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_recover_in_a_mode_excludes_sessions_then_leaves_out_the_total(tmp_path, mode):
    entries = [*_overflowing_sides(), _pair("E", agent="z", cost_usd=_BIG)]
    reader = _agents_stream(tmp_path, _stream_lines(entries))
    with _attempt_over(reader, comparison=_SIDES) as attempt:
        _outcome(attempt.original)
        recovery = attempt.recover(totals_mode=mode)
    assert {found.session_id for found in recovery.left_out} == {"E"}
    assert {row.session_id for row in recovery.result.report.rows} == {"A", "B", "C"}
    assert _compare_a(recovery.result).totals.cost_usd is None
    assert recovery.result.report.compare.b.totals.cost_usd == 0.25


@pytest.mark.parametrize("mode", _MODES)
def test_recover_still_returns_none_when_no_session_is_excluded(tmp_path, mode):
    reader = _agents_stream(tmp_path, _stream_lines(_overflowing_sides()))
    with _attempt_over(reader, comparison=_SIDES) as attempt:
        _outcome(attempt.original)
        assert attempt.recover(totals_mode=mode) is None


def test_an_unknown_mode_is_refused(tmp_path):
    reader = _agents_stream(tmp_path, _stream_lines([[_request("A")]]))
    with _attempt_over(reader) as attempt:
        with pytest.raises(ValueError):
            attempt.original(totals_mode="yaml")
        with pytest.raises(ValueError):
            attempt.recover(totals_mode="yaml")


def test_a_mode_spelled_as_text_is_the_member_of_that_name():
    modes = _stream_read.TotalsMode
    assert [modes(text) for text in ("strict", "text", "json")] == list(modes)
    assert _stream_read._checked_mode("json") is modes.JSON
    assert _stream_read._checked_mode(modes.TEXT) is modes.TEXT
    with pytest.raises(ValueError, match="totals_mode must be one of"):
        _stream_read._checked_mode("yaml")


def test_check_recovery_is_untouched(tmp_path):
    reader = _agents_stream(tmp_path, _stream_lines(_RECOVERY_ENTRIES))
    with _attempt_over(reader) as attempt:
        _outcome(attempt.original)
        plain = attempt.recover(for_check=True)
        assert repr(attempt.recover(for_check=True, totals_mode="strict")) == repr(plain)
    assert plain is not None and {found.session_id for found in plain.left_out}
