"""Verify stream read check recovery."""

from __future__ import annotations

from test_stream_read import (
    _BIG,
    _FIGURES,
    _FakeHandle,
    _FakePath,
    _LIST_MODEL,
    _MISSING,
    _NoScratchFiles,
    _RecordedScratchFiles,
    _agents_stream,
    _attempt_over,
    _check_diagnosis,
    _check_recover,
    _completed,
    _costs,
    _default_reader,
    _fake_reader,
    _inputs,
    _logs_path,
    _metric_line,
    _named,
    _outcome,
    _pair,
    _request,
    _stream_dir,
    _stream_lines,
    _stream_read,
    _write_stream,
    collision_store,
    errno,
    math,
    pytest,
    stream_usage,
)


def test_check_diagnosis_excludes_a_session_whose_group_cost_overflows():
    found = _check_diagnosis([_pair("B", cost_usd=_BIG)])
    assert found.excluded == {"B"}
    assert _named(found) == {"B": (("cost_usd",), False)}


def test_check_diagnosis_excludes_the_whole_session_when_one_group_fails(tmp_path):
    # `x` is healthy; the session is excluded as a whole, so the report holds none of its requests.
    entries = [_pair("B", cost_usd=_BIG), [_request("B", agent="x")], [_request("A")]]
    found = _check_diagnosis(entries)
    assert found.excluded == {"B"}
    recovery = _check_recover(_agents_stream(tmp_path, _stream_lines(entries)))
    assert {row.session_id for row in recovery.result.report.rows} == {"A"}


def test_check_diagnosis_unions_figures_across_groups_of_one_session():
    entries = [
        [
            _request("B", agent="a1", input_tokens=_BIG),
            _request("B", agent="a1", input_tokens=_BIG),
        ],
        [_request("B", agent="x", duration_ms=_BIG), _request("B", agent="x", duration_ms=_BIG)],
    ]
    assert _named(_check_diagnosis(entries)) == {"B": (("input_tokens", "duration_ms"), False)}


def test_check_diagnosis_keeps_figure_names_in_summed_fields_order():
    entries = [
        [_request("B", agent="x", **{figure: _BIG}), _request("B", agent="x", **{figure: _BIG})]
        for figure in reversed(_FIGURES)
    ]
    assert _named(_check_diagnosis(entries)) == {"B": (_FIGURES, False)}


def test_check_diagnosis_catches_order_dependent_overflow():
    def named(*values):
        return _named(_check_diagnosis([_costs("B", *values)]))

    assert named(_BIG, _BIG, -_BIG) == {"B": (("cost_usd",), False)}
    assert named(_BIG, -_BIG, _BIG) == {}
    assert named(-_BIG, _BIG, _BIG) == {}


def test_check_diagnosis_catches_opposite_infinities_together():
    both = _check_diagnosis([_costs("B", math.inf, -math.inf)])
    assert _named(both) == {"B": (("cost_usd",), False)}
    for value in (math.inf, -math.inf, math.nan):
        assert _check_diagnosis([_costs("B", value)]).excluded == frozenset()


def test_check_diagnosis_catches_named_session_integer_cost_beyond_a_float():
    found = _check_diagnosis([_costs("B", 10**308, 10**308)])
    assert _named(found) == {"B": (("cost_usd",), False)}


def test_check_diagnosis_leaves_the_none_sessions_integer_cost_alone():
    none = _MISSING
    assert _check_diagnosis([_costs(none, 10**308, 10**308)]).excluded == frozenset()
    non_cost = [_request("B", input_tokens=10**308), _request("B", input_tokens=10**308)]
    assert _check_diagnosis([non_cost]).excluded == frozenset()


def test_check_diagnosis_does_not_add_costs_across_groups_or_sessions():
    groups = [_costs("C", _BIG, agent="a1"), _costs("C", _BIG, agent="x")]
    sessions = [_costs("P", _BIG), _costs("Q", _BIG)]
    assert _check_diagnosis([*groups, *sessions]).excluded == frozenset()
    beside = _check_diagnosis([*groups, *sessions, _pair("B", cost_usd=_BIG)])
    assert beside.excluded == {"B"}
    assert _named(beside) == {"B": (("cost_usd",), False)}


def test_agents_default_still_diagnoses_its_cross_group_cost():
    entries = [_costs("C", _BIG, agent="a1"), _costs("C", _BIG, agent="x")]
    plain = _stream_read._diagnose(_stream_lines(entries), prefix=None, where=(), bindings=_inputs())
    explicit = _stream_read._diagnose(
        _stream_lines(entries), prefix=None, where=(), for_check=False
    , bindings=_inputs())
    assert _named(plain) == {"C": (("cost_usd",), False)}
    assert _named(explicit) == _named(plain)
    assert _stream_read._diagnose(
        _stream_lines(entries), prefix=None, where=(), for_check=True
    , bindings=_inputs()).excluded == frozenset()


@pytest.mark.parametrize("other", [7, 7.5, True, False])
def test_check_diagnosis_flags_text_beside_non_text_models_in_one_group(other):
    entries = [[_request("B", model="m"), _request("B", model=other)]]
    assert _named(_check_diagnosis(entries)) == {"B": ((), True)}


def test_check_diagnosis_ignores_missing_and_list_models():
    missing = [[_request("B", model="m"), _request("B", model=_MISSING)]]
    assert _check_diagnosis(missing).excluded == frozenset()
    listed = [[_request("B", model="m"), _request("B", model=_LIST_MODEL)]]
    assert _check_diagnosis(listed).excluded == frozenset()


def test_check_diagnosis_does_not_compare_models_across_groups_or_among_non_text():
    split = [[_request("B", agent="a1", model="m")], [_request("B", agent="x", model=7)]]
    assert _check_diagnosis(split).excluded == frozenset()
    for models in (("m", "n"), (7, 7.5), (True, 7), (7, False)):
        entries = [[_request("B", model=model) for model in models]]
        assert _check_diagnosis(entries).excluded == frozenset(), models


def test_check_diagnosis_keeps_failed_figures_when_models_also_fail():
    both = [_request("B", model="m", cost_usd=_BIG), _request("B", model=7, cost_usd=_BIG)]
    assert _named(_check_diagnosis([both])) == {"B": (("cost_usd",), True)}


def test_check_diagnosis_names_the_missing_session_as_none():
    none = _MISSING
    figures = _check_diagnosis([_costs(none, _BIG, _BIG)])
    assert _named(figures) == {None: (("cost_usd",), False)}
    models = _check_diagnosis([[_request(none, model="m"), _request(none, model=7)]])
    assert _named(models) == {None: ((), True)}
    # A `session.id` on the resource only does not make a session of the request.
    resource = _stream_read._diagnose(
        _stream_lines([_pair(_MISSING, cost_usd=_BIG)], resource={"session.id": "B"}),
        prefix=None, where=(), for_check=True,
     bindings=_inputs())
    assert _named(resource) == {None: (("cost_usd",), False)}


@pytest.mark.parametrize("kind", ["figures", "models", "both"])
def test_check_recovery_equals_the_stream_with_the_diagnosed_sessions_requests_removed(
    tmp_path, kind
):
    bad = {
        "figures": _pair("B", cost_usd=_BIG),
        "models": [_request("B", model="m"), _request("B", model=7)],
        "both": [_request("B", model="m", cost_usd=_BIG), _request("B", model=7, cost_usd=_BIG)],
    }[kind]
    entries = [[_request("A", cost_usd=0.25)], bad, [_completed("B")], "garbage {", ""]
    metrics = [_metric_line(("A", 0.25), ("B", 0.5))]
    (tmp_path / "full").mkdir()
    (tmp_path / "removed").mkdir()
    full = _agents_stream(tmp_path / "full", _stream_lines(entries), metrics)
    removed = _agents_stream(tmp_path / "removed", _stream_lines(entries, without={"B"}), metrics)
    strict = _stream_read._read_report(removed, prefix=None, where=(), comparison=None, bindings=_inputs())

    recovery = _check_recover(full)

    assert repr(recovery.result) == repr(strict)
    assert {found.session_id for found in recovery.left_out} == {"B"}
    assert recovery.result.report.skipped_lines == strict.report.skipped_lines


def test_check_recovery_reads_the_source_once_and_the_metrics_at_most_once(tmp_path):
    entries = [[_request("A")], _pair("B", cost_usd=_BIG)]
    logs = _stream_lines(entries)
    with _attempt_over(_default_reader(_stream_dir(tmp_path, logs))) as attempt:
        _outcome(attempt.original)
        assert attempt.recover(for_check=True) is not None
        assert list(attempt.replay()) == logs
    metrics = _FakePath(_FakeHandle([_metric_line(("A", 0.5)).encode() + b"\n"]))
    with _attempt_over(_fake_reader(_logs_path(logs), metrics)) as attempt:
        _outcome(attempt.original)
        recovery = attempt.recover(for_check=True)
        assert attempt.metrics() is attempt.metrics()
        assert list(attempt.replay()) == logs
    assert metrics.opened == 1
    assert recovery.result.report.metrics_state is stream_usage.ReadState.READ


def test_check_recovery_gives_nothing_after_a_failed_source_read(tmp_path):
    cases = [
        _FakePath(open_error=PermissionError(13, "Permission denied")),
        _FakePath(_FakeHandle([b"{}\n"], read_error=OSError(errno.EIO, "io"))),
    ]
    for path in cases:
        with _attempt_over(_fake_reader(path)) as attempt:
            original = attempt.original()
            assert attempt.recover(for_check=True) is None
            assert attempt.original().state is original.state
            assert attempt.original().reason == original.reason
    assert _check_recover(_default_reader(tmp_path / "nowhere")) is None


def test_check_recovery_removes_its_scratch_on_return_no_diagnosis_and_every_raise(tmp_path):
    files = _RecordedScratchFiles()

    def reader(entries):
        _write_stream(tmp_path, _stream_lines(entries), None)
        return stream_usage.Reader(files=files, directory=tmp_path)

    blocked = reader([_pair("B", cost_usd=_BIG), [_request("X", model=_LIST_MODEL)]])
    with pytest.raises(TypeError):
        _check_recover(blocked)
    assert not files.made[-1].exists()

    recoverable = reader([_pair("B", cost_usd=_BIG)])
    assert _check_recover(recoverable) is not None
    assert not files.made[-1].exists()

    finite = reader([[_request("A", cost_usd=0.5)]])
    assert _check_recover(finite) is None
    assert not files.made[-1].exists()
    assert len(files.made) == 3


def test_check_recovery_propagates_a_scratch_failure(tmp_path):
    _write_stream(tmp_path, _stream_lines([_pair("B", cost_usd=_BIG)]), None)
    reader = stream_usage.Reader(files=_NoScratchFiles(), directory=tmp_path)
    with pytest.raises(OSError) as raised:
        _check_recover(reader)
    assert raised.value.errno == errno.ENOSPC
