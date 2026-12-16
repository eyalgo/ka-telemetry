"""Verify stream read structured subagents."""

from __future__ import annotations

from test_stream_read import (
    _FakeHandle,
    _FakePath,
    _GROUP_POLICIES,
    _LABEL_LIST,
    _LABEL_OBJECT,
    _MISSING,
    _OVERFLOWING_B,
    _ROW_KEY_LIST,
    _attempt_over,
    _attributes,
    _completed,
    _fake_reader,
    _group_lines,
    _group_options,
    _group_reader,
    _log_line,
    _outcome,
    _read_subagents,
    _request,
    _subagent_row,
    collision_store,
    errno,
    json,
    pytest,
)


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_structured_subagent_session_id_is_read_as_absent(tmp_path, policy, held):
    lines = [_log_line(_request("A"), _completed(held))]
    report, keys = _read_subagents(tmp_path, lines, policy=policy)
    row = _subagent_row(report)
    assert (row.session_id, row.agent_type, row.count) == (None, "general", 1)
    assert (row.duration_ms, row.total_tool_uses) == (1000, 3)
    assert keys == ("session.id",)


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_structured_agent_type_is_read_as_absent(tmp_path, policy, held):
    lines = [_log_line(_request("A"), _completed("A", agent_type=held))]
    report, keys = _read_subagents(tmp_path, lines, policy=policy)
    row = _subagent_row(report)
    assert (row.session_id, row.agent_type, row.count) == ("A", None, 1)
    assert keys == ("agent_type",)


def test_both_keys_removed_name_session_id_then_agent_type(tmp_path):
    entries = [
        [_completed("A", agent_type=_LABEL_LIST)],  # agent_type is met first
        [_completed(_LABEL_OBJECT)],
    ]
    _, keys = _read_subagents(tmp_path, _group_lines(entries))
    assert keys == ("session.id", "agent_type")
    _, one_record = _read_subagents(
        tmp_path, [_log_line(_completed(_LABEL_LIST, agent_type=_LABEL_LIST))]
    )
    assert one_record == ("session.id", "agent_type")


def test_records_with_a_removed_key_share_a_row_with_records_that_carry_none(tmp_path):
    lines = [
        _log_line(
            _completed(_LABEL_LIST, agent_type="g", duration_ms=10, total_tool_uses=1),
            _completed(_MISSING, agent_type="g", duration_ms=20, total_tool_uses=2),
            _completed(_LABEL_OBJECT, agent_type="g", duration_ms=30, total_tool_uses=4),
        )
    ]
    report, keys = _read_subagents(tmp_path, lines)
    row = _subagent_row(report)
    assert (row.session_id, row.agent_type, row.count) == (None, "g", 3)
    assert (row.duration_ms, row.total_tool_uses) == (60, 7)
    assert keys == ("session.id",)


def test_a_resource_value_never_takes_the_removed_value_place(tmp_path):
    lines = [
        _log_line(
            _completed(_LABEL_LIST, agent_type=_LABEL_OBJECT),
            resource={"session.id": "from-resource", "agent_type": "from-resource"},
        )
    ]
    report, keys = _read_subagents(tmp_path, lines)
    row = _subagent_row(report)
    assert (row.session_id, row.agent_type) == (None, None)
    assert "from-resource" not in repr(report)
    assert keys == ("session.id", "agent_type")


def test_the_keys_are_named_for_a_left_out_session_and_for_a_filtered_out_row(tmp_path):
    entries = [
        [_request("G"), _completed(_LABEL_LIST)],
        [_request("A", agent=_ROW_KEY_LIST)],
        _OVERFLOWING_B,
    ]
    filtered, keys = _read_subagents(
        tmp_path, _group_lines(entries[:1]), where=(("session.id", "G"),)
    )
    assert filtered.subagents_filtered_out and filtered.subagent_rows == ()
    assert keys == ("session.id",)  # the row is not shown, the key is still named
    reader = _group_reader(tmp_path, _group_lines([entries[0], *entries[2:]]))
    with _attempt_over(reader, **_group_options("agents-text")) as attempt:
        assert _outcome(attempt.original)[0] == "raised"
        recovery = attempt.recover()
        assert [item.session_id for item in recovery.left_out] == ["B"]
        assert attempt.subagent_keys_not_used == ("session.id",)


@pytest.mark.parametrize(
    "held", [{"intValue": 7}, {"doubleValue": 1.5}, {"boolValue": True}, {"boolValue": False}]
)
def test_numbers_and_booleans_in_these_keys_are_used_as_today(tmp_path, held):
    lines = [_log_line(_request("A"), _completed(held, agent_type=held))]
    report, keys = _read_subagents(tmp_path, lines)
    plain, _ = _read_subagents(tmp_path, lines, group=False)
    assert keys == () and repr(report) == repr(plain)


def test_other_attributes_of_a_subagent_record_are_never_touched(tmp_path):
    record = _completed("A", duration_ms=_LABEL_LIST, total_tool_uses=_LABEL_OBJECT)
    lines = [_log_line(_request("A"), record)]
    report, keys = _read_subagents(tmp_path, lines)
    plain, _ = _read_subagents(tmp_path, lines, group=False)
    assert keys == () and repr(report) == repr(plain)
    assert _subagent_row(report).count == 1  # the record is read as it always was


def test_other_events_keep_a_structured_session_id(tmp_path):
    lines = [_log_line(_request(_LABEL_LIST, cost_usd=0.5), _completed("A"))]
    reader = _group_reader(tmp_path, lines)
    with _attempt_over(reader, **_group_options()) as attempt:
        report = attempt.original().report
        assert attempt.subagent_keys_not_used == ()
        assert attempt.row_keys_not_used() == ("session.id",)  # the row-key edit alone takes it
    assert _subagent_row(report).session_id == "A"
    other_event = _completed("A", **{"event.name": "other", "session.id": _LABEL_LIST})
    other = [_log_line(_request("A"), other_event)]
    assert _read_subagents(tmp_path, other)[1] == ()


def test_repetition_gives_one_name(tmp_path):
    lines = [_log_line(*([_completed(_LABEL_LIST, agent_type=_LABEL_OBJECT)] * 5))] * 3
    _, keys = _read_subagents(tmp_path, lines)
    assert keys == ("session.id", "agent_type")


def test_subagent_snapshot_is_empty_before_a_report_with_the_option_off_and_after_close(tmp_path):
    entries = [[_completed(_LABEL_LIST)], _OVERFLOWING_B]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader, **_group_options("agents-text")) as attempt:
        assert attempt.subagent_keys_not_used == ()
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.subagent_keys_not_used == ()
        assert attempt.recover() is not None
        first = attempt.subagent_keys_not_used
        assert first == ("session.id",)
        assert attempt.recover() is not None and attempt.subagent_keys_not_used == first
    assert first == ("session.id",) and attempt.subagent_keys_not_used == ()
    off = _group_reader(tmp_path, [_log_line(_request("A"), _completed("A"))])
    with _attempt_over(off, omit_structured_row_keys=True) as plain:
        plain.original()
        assert plain.subagent_keys_not_used == ()


def test_subagent_evidence_from_a_source_read_that_fails_is_discarded(tmp_path):
    good = _log_line(_completed(_LABEL_LIST)).encode() + b"\n"
    failure = OSError(errno.EIO, "Input/output error")
    failing = _FakePath(_FakeHandle([good, good], read_error=failure))
    for policy in _GROUP_POLICIES:
        with _attempt_over(_fake_reader(failing), **_group_options(policy)) as attempt:
            assert attempt.original().report is None
            assert attempt.subagent_keys_not_used == ()
    skipped = json.dumps(
        {
            "body": {
                "resourceLogs": [
                    {
                        "resource": {"attributes": []},
                        "scopeLogs": [
                            {
                                "logRecords": [
                                    {
                                        "attributes": _attributes(_completed(_LABEL_LIST))
                                        + [{"key": ["k"], "value": {}}]
                                    }
                                ]
                            }
                        ],
                    }
                ]
            }
        }
    )
    report, keys = _read_subagents(tmp_path, [skipped, _log_line(_completed("A"))])
    assert report.skipped_lines == 1 and keys == ()
