"""Verify stream read unused row keys."""

from __future__ import annotations

from test_stream_read import (
    _FIXED_ORDER,
    _FakeHandle,
    _FakePath,
    _MISSING,
    _MODEL_POLICIES,
    _OVERFLOWING_B,
    _ROW_KEYS,
    _ROW_KEY_LIST,
    _ROW_KEY_OBJECT,
    _TrackedScratchPort,
    _attempt_over,
    _completed,
    _default_reader,
    _fake_reader,
    _keys_of,
    _log_line,
    _outcome,
    _read,
    _reader_over,
    _request,
    _row_key_options,
    _row_key_reader,
    collision_store,
    errno,
    pytest,
    stream_usage,
)


def test_row_keys_not_used_names_each_removed_key_once_in_the_fixed_order(tmp_path):
    entries = [
        [_request("A", agent=_ROW_KEY_LIST)],
        [_request("B", source=_ROW_KEY_OBJECT)],
        [_request("C", run=_ROW_KEY_LIST)],
        [_request(_ROW_KEY_OBJECT)],
        [_request("A", agent=_ROW_KEY_OBJECT)] * 5,  # one key removed from many records
    ]
    assert _keys_of(tmp_path, "reversed", entries) == _FIXED_ORDER
    several = [[_request("A", agent=_ROW_KEY_LIST, source=_ROW_KEY_LIST, run=_ROW_KEY_LIST)]]
    assert _keys_of(tmp_path, "several", several) == _FIXED_ORDER[1:]
    one = [[_request(_ROW_KEY_LIST, agent=_ROW_KEY_LIST)]]
    assert _keys_of(tmp_path, "two", one) == ("session.id", "agent.name")
    assert isinstance(_keys_of(tmp_path, "type", one), tuple)


def test_row_keys_not_used_is_empty_when_nothing_was_removed(tmp_path):
    structured = {key: _ROW_KEY_LIST for key in _ROW_KEYS if key != "session.id"}
    entries = [
        [_request("A", run=7, source=True, agent=2.5)],
        [_request("B", run={"stringValue": None}, source=_MISSING, agent="x")],
        [_request("C", run={}, source={"intValue": "7"})],
    ]
    assert _keys_of(tmp_path, "scalars", entries) == ()
    resource = [[_request("A")]]
    reader = _row_key_reader(tmp_path, "resource", resource)
    (tmp_path / "resource" / "logs.jsonl").write_text(
        _log_line(_request("A"), resource={key: _ROW_KEY_LIST for key in _ROW_KEYS}) + "\n"
    )
    with _attempt_over(reader, **_row_key_options("agents-text", True)) as attempt:
        attempt.original()
        assert attempt.row_keys_not_used() == ()
    other_event = [[_request("A"), _completed("A", **structured)]]
    assert _keys_of(tmp_path, "event", other_event) == ()


@pytest.mark.parametrize("policy", [None, *_MODEL_POLICIES])
def test_row_keys_not_used_is_empty_with_the_option_off(tmp_path, policy):
    entries = [[_request("A", agent=_ROW_KEY_LIST)]]
    reader = _row_key_reader(tmp_path, "off", entries)
    with _attempt_over(reader, **_row_key_options(policy, False)) as attempt:
        assert _outcome(attempt.original)[:2] == ("raised", TypeError)
        assert attempt.row_keys_not_used() == ()
    plain = _row_key_reader(tmp_path, "plain", [[_request("A")]])
    with _attempt_over(plain, **_row_key_options(policy, False)) as attempt:
        attempt.original()
        assert attempt.row_keys_not_used() == ()


def test_row_keys_not_used_is_empty_before_a_report_after_close_and_on_an_unread_source(tmp_path):
    entries = [[_request("A", agent=_ROW_KEY_LIST)]]
    reader = _row_key_reader(tmp_path, "before", entries)
    with _attempt_over(reader, **_row_key_options("check", True)) as attempt:
        assert attempt.row_keys_not_used() == ()
        attempt.original()
        named = attempt.row_keys_not_used()
        assert named == ("agent.name",)
    assert attempt.row_keys_not_used() == ()  # closed: nothing report-sized outlives the attempt
    assert named == ("agent.name",)  # what was handed out stays valid

    missing = _default_reader(tmp_path / "nowhere")
    with _attempt_over(missing, omit_structured_row_keys=True) as attempt:
        assert attempt.original().report is None
        assert attempt.row_keys_not_used() == ()
    lines = (_log_line(_request("A", agent=_ROW_KEY_LIST)).encode() + b"\n",)
    midway = _FakePath(_FakeHandle(lines, read_error=OSError(errno.EIO, "io")))
    with _attempt_over(_fake_reader(midway), omit_structured_row_keys=True) as attempt:
        assert attempt.original().report is None  # read part-way, then failed
        assert attempt.row_keys_not_used() == ()


def test_a_removed_session_id_is_evidence_of_the_missing_identity(tmp_path):
    entries = [[_request(_ROW_KEY_LIST)], [_request("A")]]
    assert _keys_of(tmp_path, "none", entries) == ("session.id",)
    assert _keys_of(tmp_path, "a", entries, left_out=frozenset({"A"})) == ("session.id",)
    assert _keys_of(tmp_path, "gone", entries, left_out=frozenset({None})) == ()


def test_a_key_removed_only_from_left_out_sessions_is_not_named(tmp_path):
    entries = [[_request("B", agent=_ROW_KEY_LIST)], [_request("A")]]
    assert _keys_of(tmp_path, "all", entries) == ("agent.name",)
    assert _keys_of(tmp_path, "left", entries, left_out=frozenset({"B"})) == ()


def test_a_key_removed_from_a_left_out_and_a_retained_session_stays_named(tmp_path):
    entries = [[_request("B", agent=_ROW_KEY_LIST)], [_request("C", agent=_ROW_KEY_OBJECT)]]
    assert _keys_of(tmp_path, "both", entries, left_out=frozenset({"B"})) == ("agent.name",)
    mixed = [
        [_request("B", agent=_ROW_KEY_LIST, source=_ROW_KEY_LIST)],
        [_request("C", agent=_ROW_KEY_LIST)],
    ]
    assert _keys_of(tmp_path, "mixed", mixed, left_out=frozenset({"B"})) == ("agent.name",)


def test_a_session_excluded_internally_but_not_named_still_counts(tmp_path):
    entries = [
        _OVERFLOWING_B,
        [_request("A")],
    ]
    reader = _row_key_reader(tmp_path, "unselected", entries)
    options = _row_key_options("agents-text", True, where=(("session.id", "A"),))
    with _attempt_over(reader, **options) as attempt:
        assert _outcome(attempt.original)[0] == "raised"
        recovery = attempt.recover()
        assert recovery is not None and recovery.left_out == ()  # B is left out, and not named
        named = frozenset(item.session_id for item in recovery.left_out)
        assert attempt.row_keys_not_used(named) == ("agent.name",)
    whole = _row_key_reader(tmp_path, "whole", entries)
    with _attempt_over(whole, **_row_key_options("agents-text", True)) as attempt:
        assert _outcome(attempt.original)[0] == "raised"  # nothing filtered: B is named
        recovery = attempt.recover()
        named = frozenset(item.session_id for item in recovery.left_out)
        assert named == {"B"} and attempt.row_keys_not_used(named) == ()


@pytest.mark.parametrize(
    "options",
    [
        {"where": (("session.id", "nobody"),)},
        {"where": (("agent.name", "x"),)},
        {"prefix": "team"},
        {"comparison": ("agent.name", "x", "y")},
    ],
)
def test_evidence_ignores_where_prefix_and_compare(tmp_path, options):
    entries = [
        [_request("A", agent=_ROW_KEY_LIST, **{"team.n": "t"}), _request("G", agent="x")],
        [_request("C", source=_ROW_KEY_OBJECT, agent="y")],
    ]
    plain = _keys_of(tmp_path, "plain", entries)
    assert plain == ("query_source", "agent.name")
    assert _keys_of(tmp_path, "filtered", entries, **options) == plain


def test_evidence_after_recovery_comes_from_the_rebuilt_report(tmp_path):
    entries = [
        _OVERFLOWING_B,
        [_request("A", source=_ROW_KEY_LIST)],
    ]
    reader = _row_key_reader(tmp_path, "rebuilt", entries)
    with _attempt_over(reader, **_row_key_options("agents-text", True)) as attempt:
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.row_keys_not_used() == ()  # no report yet: nothing may be named
        recovery = attempt.recover()
        named = frozenset(item.session_id for item in recovery.left_out)
        assert named == {"B"}
        assert attempt.row_keys_not_used(named) == ("query_source",)
        assert attempt.row_keys_not_used() == ("query_source", "agent.name")


def test_a_second_report_in_another_mode_names_the_same_keys(tmp_path):
    entries = [
        [_request("A", agent=_ROW_KEY_LIST)],
        [_request(_ROW_KEY_LIST, source=_ROW_KEY_OBJECT)],
    ]
    reader = _row_key_reader(tmp_path, "modes", entries)
    expected = ("session.id", "query_source", "agent.name")
    with _attempt_over(reader, **_row_key_options("agents-json", True)) as attempt:
        attempt.original()
        assert attempt.row_keys_not_used() == expected
        attempt.original(totals_mode="json")
        attempt.original(totals_mode="text")
        assert attempt.recover() is None
        assert attempt.row_keys_not_used() == expected


def test_the_source_is_read_once_and_scratch_is_removed_with_the_option_on():
    logs = [_log_line(*_OVERFLOWING_B)]
    unread = stream_usage.ReadOutcome(state=stream_usage.ReadState.NOTHING_RECEIVED)
    port = _TrackedScratchPort(**{"logs.jsonl": _read(logs), "metrics.jsonl": unread})
    with _attempt_over(_reader_over(port), **_row_key_options("check", True)) as attempt:
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.recover(for_check=True) is not None
        _outcome(lambda: attempt.original(totals_mode="json"))
        attempt.row_keys_not_used()
        assert all(path.exists() for path in port.scratch_paths)
    assert port.calls == ["logs.jsonl", "metrics.jsonl"]
    assert port.scratch_allocations == 1 and not any(p.exists() for p in port.scratch_paths)
    with pytest.raises(RuntimeError):
        with _attempt_over(_reader_over(port), **_row_key_options("check", True)) as attempt:
            _outcome(attempt.original)
            raise RuntimeError("after the report")
    assert port.scratch_allocations == 2 and not any(p.exists() for p in port.scratch_paths)


def test_the_returned_tuple_is_a_copy(tmp_path):
    reader = _row_key_reader(tmp_path, "copy", [[_request("A", agent=_ROW_KEY_LIST)]])
    with _attempt_over(reader, **_row_key_options("agents-text", True)) as attempt:
        attempt.original()
        first = attempt.row_keys_not_used()
        assert first == ("agent.name",)
        assert attempt.row_keys_not_used() == first
        kept = attempt.row_keys_not_used(frozenset({"A"}))
        assert kept == () and attempt.row_keys_not_used() == first
    assert first == ("agent.name",) and attempt.row_keys_not_used() == ()
