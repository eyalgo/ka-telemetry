"""Verify stream read unasked models."""

from __future__ import annotations

from test_stream_read import (
    _DECODER_FAILURE_LINE,
    _LinePort,
    _STREAM,
    _UNHASHABLE,
    _UNHASHABLE_ATTRIBUTE_KEY,
    _WatchedFiles,
    _WatchedFilesOver,
    _default_reader,
    _fail_the_log_decoder_on_the_marker_line,
    _form_two_stream,
    _log_line,
    _lookup_over,
    _request,
    _rows_costing,
    _stream_read,
    _write_stream,
    collision_store,
    errno,
    math,
    pytest,
    stream_usage,
)


@pytest.mark.parametrize(
    "records",
    [
        pytest.param([_request("B", model=_UNHASHABLE)], id="list model"),
        pytest.param([_request("B", model={"stringValue": {"name": "m"}})], id="object model"),
        pytest.param([_request("B", model="m"), _request("B", model=7)], id="text then number"),
        pytest.param([_request("B", model=7), _request("B", model="m")], id="number then text"),
    ],
)
def test_an_unasked_sessions_unbuildable_model_takes_no_asked_id_away(records):
    lines = [_log_line(_request("A")), _log_line(_request("C")), *map(_log_line, records)]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)
    assert _lookup_over(_LinePort(lines), ["A", "C"]) == ("A", "C")
    assert _lookup_over(_LinePort(lines), ["C", "A", "nobody"]) == ("C", "A")


def test_a_lone_numeric_model_on_an_unasked_session_keeps_the_match():
    lines = _form_two_stream([_request("B", model=7)])
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_text_and_a_number_model_in_different_unasked_rows_keep_the_match():
    lines = _form_two_stream([_request("B", model="m"), _request("B", agent="a2", model=7)])
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_an_asked_sessions_own_lone_numeric_model_keeps_its_old_match():
    lines = [_log_line(_request("A")), _log_line(_request("B", model=7))]
    assert _lookup_over(_LinePort(lines), ["A", "B"]) == ("A", "B")


def test_a_bad_model_on_an_event_that_is_not_an_api_request_is_not_form_two():
    odd = _request("B", model=_UNHASHABLE) | {"event.name": "tool_result"}
    assert _lookup_over(_LinePort(_form_two_stream([odd])), ["A"]) == ("A",)


@pytest.mark.parametrize(
    "records",
    [
        pytest.param([_request("C", cost_usd=1e308), _request("C", cost_usd=1e308)], id="cost"),
        pytest.param([_request("C", run=_UNHASHABLE)], id="key"),
        pytest.param(
            [
                _request("C", cost_usd=1e308),
                _request("C", cost_usd=1e308),
                _request("C", run=_UNHASHABLE),
            ],
            id="cost and key",
        ),
    ],
)
def test_an_unasked_cost_or_key_failure_alone_still_matches(records):
    assert _lookup_over(_LinePort(_form_two_stream(records)), ["A"]) == ("A",)


def test_an_unasked_cost_or_key_failure_beside_an_unasked_structured_model_still_matches():
    records = [
        _request("C", cost_usd=1e308),
        _request("C", cost_usd=1e308),
        _request("C", agent="a2", run=_UNHASHABLE),
        _request("B", model=_UNHASHABLE),
    ]
    assert _lookup_over(_LinePort(_form_two_stream(records)), ["A"]) == ("A",)


@pytest.mark.parametrize("position", ["before", "between", "after"])
def test_an_unasked_structured_model_is_read_past_on_either_side_of_the_asked_rows(position):
    bad = [_log_line(_request("B", model=_UNHASHABLE))]
    first, second = [_log_line(_request("A")), _log_line(_request("A", agent="a2"))]
    lines = {
        "before": [*bad, first, second],
        "between": [first, *bad, second],
        "after": [first, second, *bad],
    }[position]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize("keys", [(1, 1.0), (1, True), (math.nan, math.nan)])
def test_equal_and_nan_row_keys_of_unasked_rows_group_across_a_spill(keys):
    # `B`'s two records share one row only if their equal keys group across the spill; then the
    # row's text and number models leave `B` out, and the cost too large for a float on another of
    # `B`'s rows stops nothing, so `agents` finishes and leaves the asked overflowing `O` out.
    first, second = keys
    filler = [
        _log_line(_request("B", agent=f"filler-{n}", model="m"))
        for n in range(_stream_read._RESIDENT_ROWS * 3)
    ]
    lines = [
        _log_line(_request("A")),
        *_rows_costing("O", 1e308, 1e308),
        _log_line(_request("B", run=first, model="m")),
        *filler,
        _log_line(_request("B", run=second, model=7)),
        _log_line(_request("B", agent="stopper", cost_usd=10**400)),
    ]
    assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A",)


def test_unequal_row_keys_of_unasked_rows_stay_two_rows_across_a_spill():
    filler = [
        _log_line(_request("B", agent=f"filler-{n}", model="m"))
        for n in range(_stream_read._RESIDENT_ROWS * 3)
    ]
    lines = [
        _log_line(_request("A")),
        _log_line(_request("B", run=1, model="m")),
        *filler,
        _log_line(_request("B", run=2, model=7)),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_failure_while_the_model_state_spills_leaves_no_match_and_no_scratch(monkeypatch):
    import sqlite3

    files = _WatchedFiles()
    port_lines = [_log_line(_request("A"))] + [
        _log_line(_request("B", agent=f"agent-{n}", model="m"))
        for n in range(_stream_read._RESIDENT_ROWS * 3)
    ]

    def refuse(*args, **kwargs):
        raise sqlite3.OperationalError("scratch refused")

    monkeypatch.setattr(sqlite3, "connect", refuse)
    reader_files = _WatchedFilesOver(files, port_lines)
    with pytest.raises(sqlite3.OperationalError, match="scratch refused"):
        stream_usage.agent_session_matches(
            ("A",), stream_usage.Reader(files=reader_files, directory=_STREAM)
        )
    assert files.directories and not any(path.exists() for path in files.directories)


def test_the_models_of_unasked_rows_need_no_state_that_grows_with_their_number():
    import tracemalloc

    def peak(count):
        lines = [_log_line(_request("A"))] + [
            _log_line(_request("B", agent=f"agent-{n}", model=f"model-{n}")) for n in range(count)
        ]
        port = _LinePort(lines)
        tracemalloc.start()
        try:
            assert _lookup_over(port, ["A"]) == ("A",)
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    small, large = peak(3_000), peak(30_000)
    assert large <= 1.5 * small, (small, large)


def test_distinct_ids_come_back_in_first_asked_order():
    lines = [
        _log_line(_request("A")),
        _log_line(_request("B", cost_usd=0)),
        _log_line(_request("C") | {"event.name": "tool_result"}),
        _log_line(_request("AB")),
    ]
    assert _lookup_over(_LinePort(lines), ["B", "A", "B", "absent", "C", "A"]) == ("B", "A")
    assert _lookup_over(_LinePort(lines), ["A", "B"]) == ("A", "B")


def test_a_malformed_line_is_skipped_and_a_decoding_exception_propagates(monkeypatch):
    assert _lookup_over(_LinePort(["not json", _log_line(_request("A"))]), ["A"]) == ("A",)
    # A line with an array key is skipped like a malformed one, so the valid A line beside it
    # still looks up.
    both_orders = (
        [_log_line(_request("A")), _UNHASHABLE_ATTRIBUTE_KEY],
        [_UNHASHABLE_ATTRIBUTE_KEY, _log_line(_request("A"))],
    )
    for lines in both_orders:
        assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)
    # A decoder failure still propagates from the lookup.
    _fail_the_log_decoder_on_the_marker_line(monkeypatch)
    with pytest.raises(RuntimeError, match="the decoder failed"):
        _lookup_over(_LinePort([_log_line(_request("A")), _DECODER_FAILURE_LINE]), ["A"])


@pytest.mark.parametrize("failure", [OSError(errno.EIO, "read failed"), RuntimeError("close")])
def test_a_port_that_fails_part_way_yields_no_partial_match(failure):
    port = _LinePort([_log_line(_request("A")), _log_line(_request("B"))], failure=failure)
    with pytest.raises(type(failure)):
        _lookup_over(port, ["A", "B"])


@pytest.mark.parametrize(
    "state",
    [state for state in stream_usage.ReadState if state is not stream_usage.ReadState.READ],
)
def test_a_read_that_did_not_succeed_gives_no_match(state):
    assert _lookup_over(_LinePort([_log_line(_request("A"))], state=state), ["A"]) == ()


def test_the_real_port_answers_a_missing_and_an_empty_stream_with_no_match(tmp_path):
    reader = _default_reader(tmp_path)
    assert stream_usage.agent_session_matches(("A",), reader) == ()
    (tmp_path / "logs.jsonl").write_bytes(b"")
    assert stream_usage.agent_session_matches(("A",), reader) == ()


def test_the_real_port_matches_what_a_file_holds(tmp_path):
    _write_stream(tmp_path, [_log_line(_request("A")), _log_line(_request("B"))])
    assert stream_usage.agent_session_matches(("B", "A"), _default_reader(tmp_path)) == ("B", "A")


def test_no_ids_read_nothing():
    port = _LinePort([_log_line(_request("A"))])
    assert _lookup_over(port, []) == ()
    assert port.read_paths == []


def test_one_read_of_logs_only(monkeypatch):
    import subprocess

    def spawned(*args, **kwargs):
        raise AssertionError("a subprocess was started")

    monkeypatch.setattr(subprocess, "Popen", spawned)
    port = _LinePort([_log_line(_request(f"s{n}")) for n in range(30)])
    ids = [f"s{n}" for n in range(30)]
    assert _lookup_over(port, ids) == tuple(ids)
    assert port.read_paths == [_STREAM / "logs.jsonl"]
