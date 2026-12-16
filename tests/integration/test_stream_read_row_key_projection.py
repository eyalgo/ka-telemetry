"""Verify stream read row key projection."""

from __future__ import annotations

from test_stream_read import (
    _MISSING,
    _MODEL_POLICIES,
    _OVERFLOWING_B,
    _ROW_KEYS,
    _ROW_KEY_ENTRIES,
    _ROW_KEY_LIST,
    _ROW_KEY_OBJECT,
    _ROW_KEY_OPTION_SETS,
    _STRUCTURED_LIST,
    _STRUCTURED_ROW_VALUES,
    _VALUE_ENVELOPES,
    _agents_stream,
    _assert_reads_the_edited_stream,
    _attempt_over,
    _completed,
    _inputs,
    _log_line,
    _metric_line,
    _observed,
    _outcome,
    _record_of,
    _request,
    _row_key_options,
    _row_key_reader,
    _stream_read,
    _without_structured_row_keys,
    collision_store,
    pytest,
)


@pytest.mark.parametrize("key", _ROW_KEYS)
@pytest.mark.parametrize("envelope", _VALUE_ENVELOPES)
@pytest.mark.parametrize("value", _STRUCTURED_ROW_VALUES)
def test_row_key_projection_removes_a_list_or_object_value_of_each_row_key(key, envelope, value):
    record = _record_of(_request("A", **{key: {envelope: value}}))
    assert key in record.record_attrs
    projected = _stream_read._RowKeyProjection( bindings=_inputs())(record)
    assert key not in projected.record_attrs


@pytest.mark.parametrize("key", _ROW_KEYS)
@pytest.mark.parametrize(
    "held",
    [
        {"stringValue": "s"},
        {"intValue": 7},
        {"intValue": "7"},
        {"doubleValue": 1.5},
        {"boolValue": True},
        {"boolValue": False},
        {"stringValue": None},
        {},
        _MISSING,
    ],
)
def test_row_key_projection_keeps_values_that_are_not_structured(key, held):
    record = _record_of(_request("A", **{key: held}))
    projected = _stream_read._RowKeyProjection( bindings=_inputs())(record)
    assert projected is record
    assert projected.record_attrs == record.record_attrs


def test_row_key_projection_leaves_other_events_alone():
    projection = _stream_read._RowKeyProjection( bindings=_inputs())
    structured = {key: _ROW_KEY_LIST for key in _ROW_KEYS}
    for fields in (structured, {**structured, "model": "m"}):
        completed = _record_of(_completed("A", **fields))
        assert projection(completed) is completed
    unnamed = _record_of({"session.id": _ROW_KEY_LIST, "agent.name": _ROW_KEY_OBJECT})
    assert projection(unnamed) is unnamed
    other = _record_of(_completed("A", **{"event.name": "other", **structured}))
    assert projection(other) is other


def test_row_key_projection_does_not_mutate_what_it_was_given(tmp_path):
    projection = _stream_read._RowKeyProjection( bindings=_inputs())
    request = _record_of(
        _request(_ROW_KEY_LIST, agent=_ROW_KEY_OBJECT),
        resource={"session.id": _ROW_KEY_LIST, "agent.name": _ROW_KEY_OBJECT},
    )
    before = (dict(request.record_attrs), dict(request.resource_attrs))
    projected = projection(request)
    assert (dict(request.record_attrs), dict(request.resource_attrs)) == before
    assert projected is not request
    assert projected.record_attrs is not request.record_attrs
    assert projected.resource_attrs is request.resource_attrs
    assert projected.resource_attrs["session.id"] == ["s"]  # a resource attribute is no row key

    lines = [
        _log_line(_request(_ROW_KEY_LIST, agent=_ROW_KEY_OBJECT)),
        "garbage {",
        _log_line(_completed("A")),
    ]
    reader = _agents_stream(tmp_path, lines)
    with _attempt_over(reader, omit_structured_row_keys=True) as attempt:
        attempt.original()
        assert list(attempt.replay()) == lines


def test_row_key_projection_removes_only_the_row_keys():
    record = _record_of(
        _request(
            _ROW_KEY_LIST,
            run=_ROW_KEY_OBJECT,
            model="m",
            cost_usd=0.5,
            **{"team.a": _ROW_KEY_LIST, "team.b": "t"},
        )
    )
    projected = _stream_read._RowKeyProjection( bindings=_inputs())(record)
    removed = {"session.id", "workflow.run_id"}
    assert projected.record_attrs == {
        key: value for key, value in record.record_attrs.items() if key not in removed
    }
    assert projected.record_attrs["team.a"] == ["s"]  # a structured prefix label is no row key
    assert projected.record_attrs["cost_usd"] == 0.5 and projected.record_attrs["model"] == "m"


@pytest.mark.parametrize("policy", [None, *_MODEL_POLICIES])
@pytest.mark.parametrize("options", _ROW_KEY_OPTION_SETS)
def test_opt_in_original_report_equals_the_report_of_the_edited_stream(
    tmp_path, policy, options
):
    expected = _assert_reads_the_edited_stream(tmp_path, _ROW_KEY_ENTRIES, policy, **options)
    assert expected[0].startswith("('value'")  # the edited stream finishes; so must the opt-in


@pytest.mark.parametrize("policy", [None, *_MODEL_POLICIES])
def test_opt_in_original_report_merges_a_missing_key_row_and_reads_a_metrics_file(
    tmp_path, policy
):
    entries = [
        [_request("A", agent=_ROW_KEY_LIST, cost_usd=0.25)],
        [_request("A", agent=_MISSING, cost_usd=0.5)],
        [_request("B", cost_usd=0.5)],
    ]
    metrics = [_metric_line(("A", 0.75), ("B", 0.5))]
    _assert_reads_the_edited_stream(tmp_path, entries, policy, metrics=metrics)
    reader = _row_key_reader(tmp_path, "merged", entries, metrics)
    with _attempt_over(reader, **_row_key_options(policy, True)) as attempt:
        report = attempt.original().report
    merged = [row for row in report.rows if row.session_id == "A"]
    assert [(row.agent_name, row.request_count, row.cost_usd) for row in merged] == [
        (None, 2, 0.75)
    ]
    assert [check.session_id for check in report.metrics_check] == ["A", "B"]


def test_opt_in_without_a_model_policy_reads_the_edited_stream(tmp_path):
    entries = [
        [_request(_ROW_KEY_LIST, cost_usd=0.5), _request(_MISSING, cost_usd=0.25)],
        [_request("A", run=_ROW_KEY_OBJECT, source=_ROW_KEY_LIST, agent=_ROW_KEY_LIST)],
    ]
    expected = _assert_reads_the_edited_stream(tmp_path, entries, None)
    assert expected[0].startswith("('value'")
    with _attempt_over(_row_key_reader(tmp_path, "off", entries)) as attempt:
        assert _outcome(attempt.original)[:2] == ("raised", TypeError)  # the default is unchanged


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_opt_in_groups_models_after_the_row_key_is_removed(tmp_path, policy):
    entries = [
        [
            _request(_ROW_KEY_LIST, model="m", cost_usd=0.5),
            _request(_MISSING, model=7, cost_usd=0.25),  # one row with the one above, once edited
        ],
        [_request(_ROW_KEY_OBJECT, model=_STRUCTURED_LIST, agent="y", cost_usd=0.125)],
    ]
    expected = _assert_reads_the_edited_stream(tmp_path, entries, policy)
    edited = _row_key_reader(tmp_path, "check-edited", _without_structured_row_keys(entries))
    with _attempt_over(edited, **_row_key_options(policy, False)) as attempt:
        recovery = attempt.recover(for_check=policy == "check")
    assert recovery is not None
    assert [(item.session_id, item.models_not_compared) for item in recovery.left_out] == [
        (None, True)
    ]  # the edited stream leaves the merged session out by the model rule: so does the opt-in
    assert expected[3].startswith("('value'")


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_opt_in_model_notice_names_the_effective_session(tmp_path, policy):
    entries = [[_request(_ROW_KEY_LIST, model=_STRUCTURED_LIST, cost_usd=0.5)]]
    expected = _assert_reads_the_edited_stream(tmp_path, entries, policy)
    assert expected[-1] == (None,)


@pytest.mark.parametrize("policy", [None, *_MODEL_POLICIES])
@pytest.mark.parametrize("for_check", [False, True])
def test_opt_in_recovery_equals_the_recovery_of_the_edited_stream(tmp_path, policy, for_check):
    entries = [
        [_request("A", agent=_ROW_KEY_LIST, cost_usd=0.5)],
        _OVERFLOWING_B,
        [_request(_ROW_KEY_LIST, source=_ROW_KEY_OBJECT, cost_usd=0.25)],
    ]
    opted = _row_key_reader(tmp_path, "opted", entries)
    edited = _row_key_reader(tmp_path, "edited", _without_structured_row_keys(entries))
    expected = _observed(edited, policy, False, for_check=for_check)
    assert _observed(opted, policy, True, for_check=for_check) == expected
    if not for_check:  # the stream is not vacuous: `agents` cannot add B up, so it leaves B out
        with _attempt_over(edited, **_row_key_options(policy, False)) as attempt:
            recovery = attempt.recover()
        assert [item.session_id for item in recovery.left_out] == ["B"]


@pytest.mark.parametrize("policy", [None, *_MODEL_POLICIES])
def test_opt_in_report_is_the_same_on_a_repeat_call_and_in_another_mode(tmp_path, policy):
    entries = [
        _OVERFLOWING_B,
        [_request("A", run=_ROW_KEY_OBJECT, cost_usd=0.5)],
    ]
    expected = _assert_reads_the_edited_stream(tmp_path, entries, policy)
    reader = _row_key_reader(tmp_path, "twice", entries)
    with _attempt_over(reader, **_row_key_options(policy, True)) as attempt:
        first = repr(_outcome(attempt.original))
        assert repr(_outcome(attempt.original)) == first == expected[0]
        in_json = repr(_outcome(lambda: attempt.original(totals_mode="json")))
        assert in_json == expected[2]
