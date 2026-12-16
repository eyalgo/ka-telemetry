"""Verify stream read session order."""

from __future__ import annotations

from test_stream_read import (
    _CLEAN_A,
    _LinePort,
    _MISSING,
    _SPELLINGS_SHARED,
    _STREAM,
    _ScratchContext,
    _ScriptedScratchPort,
    _agents_command,
    _assert_same_report,
    _completed,
    _completed_sessions,
    _default_reader,
    _form_one,
    _form_two,
    _log_line,
    _lookup_outcome,
    _lookup_over,
    _metric_line,
    _request,
    _spilling,
    _stream_read,
    _write_stream,
    collision_store,
    errno,
    os,
    pytest,
    stream_usage,
)


def test_the_session_key_puts_text_before_numbers_and_keeps_every_value():
    shuffled = [10, "B", True, "A", 1.5]
    ordered = sorted(shuffled, key=_stream_read._session_sort_key)
    assert [repr(value) for value in ordered] == ["'A'", "'B'", "True", "1.5", "10"]
    # An integer past a float's range orders by its own value, and neither it nor a float is
    # converted to compare.
    huge = 10**400
    values = [huge, float("inf"), 1e308, -huge, float("-inf"), 0, False]
    assert sorted(values, key=_stream_read._session_sort_key) == [
        float("-inf"), -huge, 0, False, 1e308, huge, float("inf"),
    ]
    assert [type(value) for value in sorted(values, key=_stream_read._session_sort_key)] == [
        float, int, int, bool, float, int, float,
    ]
    # NaN is accepted and promised no place.
    assert len(sorted([float("nan"), "A", 7], key=_stream_read._session_sort_key)) == 3


@pytest.mark.parametrize("with_requests", [False, True])
@pytest.mark.parametrize("arrival", [[10, "B", 0, "A", 1.5], [1.5, "A", 0, "B", 10]])
def test_completed_agents_of_mixed_sessions_finish_in_the_stated_order(arrival, with_requests):
    records = [_completed(session) for session in arrival]
    if with_requests:
        records += [_request(session) for session in arrival]
    pairs = _completed_sessions([_log_line(*records)])
    assert [repr(session) for session, _ in pairs] == ["0", "'A'", "'B'", "1.5", "10"]


def test_a_number_beside_a_record_with_no_session_finishes():
    pairs = _completed_sessions([_log_line(_completed(7), _completed(_MISSING))])
    assert [repr(session) for session, _ in pairs] == ["None", "7"]


def test_empty_id_treatment_and_agent_type_order_are_kept():
    records = [
        _completed(_MISSING, "b"), _completed("", "a"), _completed(0, "a"),
        _completed(False, "b"), _completed("A", "a"), _completed(-1, "a"),
    ]
    # No session, empty text, zero and false order as the empty id does: ahead of every session
    # that has one, then by agent type, and equal ones in the order first read.
    pairs = _completed_sessions([_log_line(*records)])
    assert [repr(pair) for pair in pairs] == [
        "('', 'a')", "(0, 'a')", "(None, 'b')", "(False, 'b')", "('A', 'a')", "(-1, 'a')",
    ]
    reversed_pairs = _completed_sessions([_log_line(*records[::-1])])
    assert [repr(pair) for pair in reversed_pairs] == [
        "(0, 'a')", "('', 'a')", "(False, 'b')", "(None, 'b')", "('A', 'a')", "(-1, 'a')",
    ]


@pytest.mark.parametrize(
    "arrival",
    [[10, "B", True, "A", 1.5], [1.5, "A", "B", 10, True], [True, 10, 1.5, "B", "A"]],
)
def test_totals_lines_come_in_the_stated_order(arrival):
    outcome = _assert_same_report([_log_line(*(_request(session) for session in arrival))])
    assert outcome[0] == "value", outcome
    report = outcome[1]
    assert [repr(check.session_id) for check in report.metrics_check] == [
        "'A'", "'B'", "True", "1.5", "10",
    ]
    # Agent rows keep their order: cost highest first, ties in the order first read.
    assert [repr(row.session_id) for row in report.rows] == [repr(s) for s in arrival]


def test_text_seven_and_number_seven_stay_two_sessions():
    outcome = _assert_same_report([_log_line(_request("7"), _request(7), _request("7"))])
    assert outcome[0] == "value", outcome
    rows = {repr(row.session_id): row.request_count for row in outcome[1].rows}
    assert rows == {"'7'": 2, "7": 1}
    assert [repr(check.session_id) for check in outcome[1].metrics_check] == ["'7'", "7"]


@pytest.mark.parametrize("read_in_order", [(1, 1.0, True), (1.0, True, 1), (True, 1, 1.0)])
def test_one_one_point_zero_and_true_stay_one_session(read_in_order):
    first = read_in_order[0]
    logs = [_log_line(*(_request(session) for session in ("A", *read_in_order)))]
    outcome = _assert_same_report(logs)
    assert outcome[0] == "value", outcome
    rows = {repr(row.session_id): (row.request_count, row.cost_usd) for row in outcome[1].rows}
    assert rows == {"'A'": (1, 0.5), repr(first): (3, 1.5)}
    assert repr(outcome[1].metrics_check[-1].session_id) == repr(first)


def test_a_text_metric_does_not_join_a_number_and_a_numeric_metric_does():
    logs = [_log_line(_request("A", cost_usd=0.25), _request(7, cost_usd=0.25))]
    for metric_session, joined in (("7", None), (7, 0.25)):
        report = _assert_same_report(logs, [_metric_line((metric_session, 0.25))])[1]
        by_session = {
            repr(check.session_id): check.metric_cost_usd for check in report.metrics_check
        }
        assert by_session == {"'A'": None, "7": joined}


@pytest.mark.parametrize("spilling", [False, True])
def test_the_lookup_gives_no_partial_answer_on_a_real_failure(spilling, tmp_path, monkeypatch):
    from ka_telemetry import transcript_notes

    if spilling:
        _spilling(monkeypatch)
    lines = [_CLEAN_A, _log_line(_request(7, cost_usd=1)), *_form_one("B")]
    asked = ["A", "B", "7"]
    assert _lookup_over(_LinePort(lines), asked) == ("A", "7")
    # No ask reads nothing; an ask no request names answers no match.
    port = _LinePort(lines)
    assert _lookup_over(port, []) == () and (port.read_paths, port.scratch_allocations) == ([], 0)
    assert _lookup_over(_LinePort(lines), ["absent"]) == ()
    # A read or a scratch that fails raises, and the public lookup answers nothing at all.
    for failing in (
        {"failure": RuntimeError("the read failed")},
        {"scratch_failure": OSError("no scratch")},
    ):
        with pytest.raises((RuntimeError, OSError)):
            _lookup_over(_LinePort(lines, **failing), asked)
        reader = stream_usage.Reader(files=_LinePort(lines, **failing), directory=_STREAM)
        assert transcript_notes.matched_sessions(asked, reader) == ()
    # A stream that is absent, empty or cannot be opened matches nothing.
    reader = _default_reader(tmp_path)
    assert stream_usage.agent_session_matches(("A",), reader) == ()
    _write_stream(tmp_path, [])
    assert stream_usage.agent_session_matches(("A",), reader) == ()
    _write_stream(tmp_path, lines)
    assert stream_usage.agent_session_matches(tuple(asked), reader) == ("A", "7")
    if os.geteuid() != 0:  # root reads a file whatever its mode
        (tmp_path / "logs.jsonl").chmod(0)
        assert transcript_notes.matched_sessions(asked, reader) == ()
        (tmp_path / "logs.jsonl").chmod(0o600)


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("form", [_form_one, _form_two], ids=["form one", "form two"])
@pytest.mark.parametrize("name", sorted(_SPELLINGS_SHARED))
def test_a_left_out_session_stops_nothing_beside_a_kept_one_of_its_spelling(
    name, form, reverse, spilling, tmp_path, monkeypatch
):
    # A session `agents` leaves out stops nothing, even where a session it keeps goes by the same
    # text: `agents --where` shows the kept one, so the lookup answers with it (CP-881).
    left_out, kept = _SPELLINGS_SHARED[name]
    lines = [_CLEAN_A, *form(left_out), _log_line(_request(kept, cost_usd=1))]
    lines = lines[::-1] if reverse else lines
    spelling = str(kept)
    assert _agents_command(tmp_path, lines, spelling) == (0, True)
    assert _agents_command(tmp_path, lines, "A") == (0, True)
    if spilling:
        _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["A", spelling]) == ("value", ("A", spelling))
    assert _lookup_outcome(lines, [spelling]) == ("value", (spelling,))


@pytest.mark.parametrize("spilling", [False, True])
def test_the_spellings_of_a_left_out_session_stay_out_beside_a_kept_one_of_another(
    spilling, tmp_path, monkeypatch
):
    # `1` and `True` are one session; it is left out, and takes the spelling `1` with it. The text
    # `True` is a session of its own, kept, so `True` keeps its pointer (CP-876, CP-881).
    lines = [
        *_form_one(1), _log_line(_request(True, cost_usd=1)),
        _log_line(_request("True", cost_usd=1)),
    ]
    assert _agents_command(tmp_path, lines, "True") == (0, True)
    assert _agents_command(tmp_path, lines, "1") == (0, False)
    if spilling:
        _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["True", "1"]) == ("value", ("True",))


@pytest.mark.parametrize("session", ["B", 7], ids=["text", "number"])
@pytest.mark.parametrize("spilling", [False, True])
def test_a_too_large_value_in_a_session_left_out_stops_nothing_beside_a_numeric_one(
    session, spilling, tmp_path, monkeypatch
):
    # `agents` leaves the session out for its models, so the value in it stops nothing, and the
    # lookup answers as `agents` shows rather than as it did when the mix itself stopped `agents`.
    lines = [
        _CLEAN_A, _log_line(_request(1.5, cost_usd=1)),
        _log_line(_request(session, model="m", cost_usd=10**400)),
        _log_line(_request(session, model=7, cost_usd=1)),
    ]
    assert _agents_command(tmp_path, lines, "A") == (0, True)
    assert _agents_command(tmp_path, lines, "1.5") == (0, True)
    assert _agents_command(tmp_path, lines, str(session)) == (0, False)
    if spilling:
        _spilling(monkeypatch)
    asked = ["A", str(session), "1.5"]
    assert _lookup_outcome(lines, asked) == ("value", ("A", "1.5"))


def test_a_cleanup_failure_on_a_mixed_stream_gives_no_partial_answer(tmp_path):
    from ka_telemetry import transcript_notes

    lines = [_CLEAN_A, _log_line(_request(7, cost_usd=1)), *_form_one("B")]
    cleanup = _ScratchContext(tmp_path, exit_failure=OSError(errno.EIO, "cleanup refused"))
    with pytest.raises(OSError, match="cleanup refused"):
        _lookup_over(_ScriptedScratchPort(lines, cleanup), ["A", "B", "7"])
    assert cleanup.exited == 1
    cleanup = _ScratchContext(tmp_path, exit_failure=OSError(errno.EIO, "cleanup refused"))
    reader = stream_usage.Reader(files=_ScriptedScratchPort(lines, cleanup), directory=_STREAM)
    assert transcript_notes.matched_sessions(["A", "B", "7"], reader) == ()
