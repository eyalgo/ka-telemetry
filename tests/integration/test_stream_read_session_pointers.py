"""Verify stream read session pointers."""

from __future__ import annotations

from test_stream_read import (
    _CLEAN_A,
    _DOMAIN_STREAMS,
    _FaultAt,
    _FaultyDatabase,
    _LEFT_OUT_FORMS,
    _LinePort,
    _MISSING,
    _REJECTED_KEYS,
    _REJECTING_ASK,
    _STREAM,
    _UNHASHABLE,
    _WatchedFiles,
    _WatchedFilesOver,
    _agents_command,
    _asked_of,
    _form_one,
    _form_two,
    _log_line,
    _lookup_outcome,
    _lookup_over,
    _many_rows,
    _request,
    _resource_only,
    _spilling,
    _stream_with_recoverable_rejections,
    collision_store,
    pytest,
    stream_usage,
)


@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
def test_a_left_out_session_takes_no_other_sessions_pointer(form, tmp_path):
    lines = [_CLEAN_A, *_LEFT_OUT_FORMS[form]()]
    assert _asked_of(tmp_path, lines, ["A", "B"]) == ("A",)


@pytest.mark.parametrize("a_first", [True, False])
@pytest.mark.parametrize("asked", [["A", "B"], ["B", "A"]])
@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
def test_the_answer_does_not_depend_on_record_or_ask_order(form, asked, a_first, tmp_path):
    bad = _LEFT_OUT_FORMS[form]()
    lines = [_CLEAN_A, *bad] if a_first else [*bad, _CLEAN_A]
    assert _asked_of(tmp_path, lines, asked) == ("A",)
    assert _asked_of(tmp_path, lines[::-1], asked) == ("A",)


@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
def test_a_left_out_session_asked_alone_gets_no_pointer(form, tmp_path):
    lines = [_CLEAN_A, *_LEFT_OUT_FORMS[form]()]
    assert _asked_of(tmp_path, lines, ["B"]) == ()


def test_every_asked_session_left_out_gives_no_pointer(tmp_path):
    lines = [*_form_one("A"), *_form_two("B")]
    assert _asked_of(tmp_path, lines, ["A", "B"]) == ()


@pytest.mark.parametrize("name", sorted(_DOMAIN_STREAMS))
def test_the_domain_is_what_agents_leaves_out_not_two_values(name, tmp_path):
    assert _asked_of(tmp_path, [_CLEAN_A, *_DOMAIN_STREAMS[name]], ["A", "B"]) == ("A",)


def test_two_forms_beside_each_other_leave_out_both(tmp_path):
    lines = [_CLEAN_A, *_form_one("B"), *_form_two("C")]
    assert _asked_of(tmp_path, lines, ["A", "B", "C"]) == ("A",)


def test_a_left_out_session_beside_a_list_model_on_a_clean_one(tmp_path):
    lines = [_log_line(_request("A", cost_usd=0.25, model=_UNHASHABLE)), *_form_one("B")]
    assert _asked_of(tmp_path, lines, ["A", "B"]) == ("A",)


@pytest.mark.parametrize("clean_first", [True, False])
def test_one_bad_row_removes_its_whole_session(clean_first, tmp_path):
    clean = _log_line(_request("B", agent="clean", cost_usd=0.5))
    bad_row = _form_two("B")
    lines = [clean, *bad_row] if clean_first else [*bad_row, clean]
    assert _asked_of(tmp_path, [_CLEAN_A, *lines], ["A", "B"]) == ("A",)
    assert _asked_of(tmp_path, [_CLEAN_A, *lines], ["B"]) == ()


@pytest.mark.parametrize("spilling", [False, True])
def test_survivors_come_back_once_in_first_asked_order(spilling, tmp_path, monkeypatch):
    if spilling:
        _spilling(monkeypatch)
    lines = [
        _log_line(_request("C", agent="c")),
        *_form_two("X"),
        _log_line(_request("A", agent="a")),
        _log_line(_request("B", agent="b")),
    ]
    asked = ["B", "X", "A", "B", "C", "absent", "A"]
    assert _asked_of(tmp_path, lines, asked) == ("B", "A", "C")
    assert _asked_of(tmp_path, lines, ["C", "A", "B"]) == ("C", "A", "B")


def test_an_empty_ask_reads_no_file_and_allocates_no_scratch():
    port = _LinePort([_CLEAN_A, *_form_one()])
    assert _lookup_over(port, []) == ()
    assert port.read_paths == [] and port.scratch_allocations == 0


@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
def test_an_asked_session_seen_only_on_a_tool_result_is_not_matched(form, tmp_path):
    only_a_result = _log_line(_request("T") | {"event.name": "tool_result"})
    lines = [_CLEAN_A, only_a_result, *_LEFT_OUT_FORMS[form]()]
    assert _asked_of(tmp_path, lines, ["A", "B", "T"]) == ("A",)


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "stopping_row",
    ["a retained session", "an oversized asked session", "a session left out by another row"],
)
def test_a_stream_agents_stops_on_gives_the_old_answer(
    stopping_row, reverse, spilling, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    big = _log_line(_request("C", cost_usd=10**400))
    stopper = {
        "a retained session": [big],
        "an oversized asked session": [_log_line(_request("O", cost_usd=10**400))],
        "a session left out by another row": [
            # `C` is left out for its models, so its oversized cost stops nothing: no old answer.
            big,
            *_form_two("C"),
        ],
    }[stopping_row]
    base = [_CLEAN_A, *_form_one("B"), *stopper]
    lines = base[::-1] if reverse else base
    if stopping_row == "a session left out by another row":
        # Nothing stops `agents`: `B` alone is left out, and `C` is not asked.
        assert _lookup_outcome(lines, ["A", "B"]) == ("value", ("A",))
        return
    # Where `agents` stops, the answer is the one the lookup gave before: `B`'s own row raised.
    assert _lookup_outcome(lines, ["A", "B"]) == ("raised", OverflowError)
    assert _lookup_outcome(lines, ["A"]) == ("value", ("A",))


def test_form_one_beside_an_oversized_session_keeps_the_old_answers():
    lines = [_CLEAN_A, *_form_one("B"), _log_line(_request("C", cost_usd=10**400))]
    assert _lookup_outcome(lines, ["A", "B"]) == ("raised", OverflowError)
    assert _lookup_outcome(lines, ["A"]) == ("value", ("A",))


@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
@pytest.mark.parametrize("beside", ["an asked structured model", "an asked structured row key",
                                    "an unasked mixed-type model"])
def test_item_9_cases_keep_their_answer_beside_a_left_out_session(beside, form, tmp_path):
    if beside == "an asked structured model":
        a = [_log_line(_request("A", model=_UNHASHABLE))]
    elif beside == "an asked structured row key":
        a = [_log_line(_request("A", run=_UNHASHABLE))]
    else:
        a = [_CLEAN_A, _log_line(_request("U", model="m")), _log_line(_request("U", model=7))]
    assert _asked_of(tmp_path, a, ["A"]) == ("A",)
    assert _asked_of(tmp_path, [*a, *_LEFT_OUT_FORMS[form]()], ["A", "B"]) == ("A",)


def test_structured_removal_that_merges_row_keys_still_judges_the_session_by_its_own_rows(tmp_path):
    # Two of A's records differ only in a structured run id, which is read past: one row, clean.
    a = [
        _log_line(_request("A", run=_UNHASHABLE)),
        _log_line(_request("A", run=_MISSING)),
    ]
    assert _asked_of(tmp_path, [*a, *_form_two("B")], ["A", "B"]) == ("A",)


def test_a_failure_after_a_recoverable_rejection_gives_no_partial_answer(capsys):
    from ka_telemetry import transcript_notes

    lines = _stream_with_recoverable_rejections()
    assert _lookup_over(_LinePort(lines), _REJECTING_ASK) == ("A", "B")
    for failing in (
        {"failure": RuntimeError("the read failed")},
        {"scratch_failure": OSError("no scratch")},
    ):
        port = _LinePort(lines, **failing)
        with pytest.raises((RuntimeError, OSError)):
            _lookup_over(port, _REJECTING_ASK)
        capsys.readouterr()
        assert transcript_notes.matched_sessions(list(_REJECTING_ASK), stream_usage.Reader(
            files=_LinePort(lines, **failing), directory=_STREAM)) == ()
        assert capsys.readouterr() == ("", "")


def test_a_genuine_failure_gives_no_partial_answer(monkeypatch, capsys):
    import sqlite3

    from ka_telemetry import transcript_notes

    _spilling(monkeypatch)
    lines = _stream_with_recoverable_rejections()
    port = _LinePort(lines)
    assert _lookup_over(port, _REJECTING_ASK) == ("A", "B")
    assert port.read_paths == [_STREAM / "logs.jsonl"] and port.scratch_allocations == 1
    real = sqlite3.connect

    def faulting_at(at):
        fault = _FaultAt(at)

        def connect(path, *args, **kwargs):
            return _FaultyDatabase(real(path, *args, **kwargs), fault)

        monkeypatch.setattr(sqlite3, "connect", connect)
        return fault

    faulted = 0
    for at in range(1, 5_000):
        fault = faulting_at(at)
        files = _WatchedFiles()
        reader = stream_usage.Reader(files=_WatchedFilesOver(files, lines), directory=_STREAM)
        outcome = None
        try:
            outcome = stream_usage.agent_session_matches(_REJECTING_ASK, reader)
        except sqlite3.OperationalError as failure:
            assert str(failure).startswith("injected at"), failure
            faulted += 1
            faulting_at(at)
            capsys.readouterr()
            assert transcript_notes.matched_sessions(list(_REJECTING_ASK), reader) == ()
            assert capsys.readouterr() == ("", "")
        if outcome is not None and not fault.fired:
            assert outcome == ("A", "B")  # the whole answer, and only the whole answer
            assert files.directories and not any(path.exists() for path in files.directories)
            break
        assert outcome is None  # a fault that fired never leaves a partial tuple behind
        assert files.directories and not any(path.exists() for path in files.directories)
    else:
        pytest.fail("the lookup kept making scratch operations")
    assert faulted >= 20


@pytest.mark.parametrize("spilling", [False, True])
def test_a_stopped_stream_raises_what_a_row_merged_by_structured_removal_raised_before(
    spilling, monkeypatch
):
    # With the list run id taken off, `B`'s two records are one row whose costs cannot be added; the
    # lookup as it was before keeps them two rows, which it would answer. Where `agents` stops on
    # `C`, the answer is the one `ad758a4` gave, the row's own failure raised.
    if spilling:
        _spilling(monkeypatch)
    merged = [
        _log_line(_request("B", run=_UNHASHABLE, cost_usd=1e308)),
        _log_line(_request("B", run=_MISSING, cost_usd=1e308)),
    ]
    stopper = _log_line(_request("C", cost_usd=10**400))
    assert _lookup_outcome([_CLEAN_A, *merged, stopper], ["A", "B"]) == ("raised", OverflowError)
    # Without the value that stops `agents`, `B` is left out alone.
    assert _lookup_outcome([_CLEAN_A, *merged], ["A", "B"]) == ("value", ("A",))


@pytest.mark.parametrize("first", ["int first", "bool first"])
def test_sessions_whose_row_keys_are_equal_in_python_are_judged_by_the_row_agents_builds(first):
    # `1` and `True` are sessions "1" and "True" whose records share one row key; the row holds
    # text and a number, so `agents` shows neither, and neither asked id may be answered.
    pair = [
        _log_line(_request(1, model="m", cost_usd=1)),
        _log_line(_request(True, model=7, cost_usd=1)),
    ]
    lines = [_CLEAN_A, *(pair if first == "int first" else pair[::-1])]
    assert _lookup_outcome(lines, ["1", "True", "A"]) == ("value", ("A",))


@pytest.mark.parametrize("error,form", [(OverflowError, _form_one), (TypeError, _form_two)])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("spilling", [False, True])
def test_form_one_and_form_two_beside_a_too_large_value_raise_as_they_did(
    spilling, reverse, form, error, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    base = [_CLEAN_A, *form("B"), _log_line(_request("C", cost_usd=10**400))]
    lines = base[::-1] if reverse else base
    assert _lookup_outcome(lines, ["A", "B"]) == ("raised", error)
    # Unasked, form two's models still stopped the lookup as it was before, and form one's did not.
    unasked = ("raised", TypeError) if error is TypeError else ("value", ("A",))
    assert _lookup_outcome(lines, ["A"]) == unasked


@pytest.mark.parametrize("form", [_form_one, _form_two], ids=["form one", "form two"])
@pytest.mark.parametrize("numeric_first", [False, True])
def test_sessions_of_text_and_of_numbers_finish_agents_and_the_lookup_answers_as_it_shows(
    numeric_first, form, tmp_path
):
    # `agents` orders text before numbers, so a stream naming sessions by both finishes (CP-871),
    # and the lookup answers as it shows: `B` is left out alone, `7` and `A` keep their place
    # (CP-881, CP-882). The exclusion of `B` and the clean neighbour hold in this successful report.
    numeric = _log_line(_request(7, cost_usd=1))
    lines = [_CLEAN_A, *form("B")]
    lines = [numeric, *lines] if numeric_first else [*lines, numeric]
    assert [_agents_command(tmp_path, lines, s) for s in ("A", "B", "7")] == [
        (0, True), (0, False), (0, True)
    ]
    assert _lookup_outcome(lines, ["A", "B"]) == ("value", ("A",))
    assert _lookup_outcome(lines, ["A"]) == ("value", ("A",))
    assert _lookup_outcome(lines, ["A", "B", "7"]) == ("value", ("A", "7"))


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("form", [_form_one, _form_two], ids=["form one", "form two"])
def test_a_left_out_session_beside_a_numeric_one_takes_only_its_own_pointer_on_every_mix(
    form, reverse, spilling, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    lines = [_CLEAN_A, *form("B"), _log_line(_request(7, cost_usd=1))]
    lines = lines[::-1] if reverse else lines
    assert _lookup_outcome(lines, ["A", "B", "7"]) == ("value", ("A", "7"))
    assert _lookup_outcome(lines, ["7", "B", "A", "7"]) == ("value", ("7", "A"))


@pytest.mark.parametrize("spilling", [False, True])
def test_an_ordinary_numeric_session_beside_a_too_large_value_keeps_the_old_answer(
    spilling, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    huge = _log_line(_request("C", cost_usd=10**400))
    clean = [_CLEAN_A, _log_line(_request(7, cost_usd=1)), huge]
    assert _lookup_outcome(clean, ["A", "7"]) == ("value", ("A", "7"))
    assert _lookup_outcome(clean, ["C"]) == ("value", ("C",))
    # A left-out session beside it keeps the failure the lookup held before.
    held = [_CLEAN_A, *_form_one("B"), _log_line(_request(7, cost_usd=1)), huge]
    assert _lookup_outcome(held, ["A", "B", "7"]) == ("raised", OverflowError)
    assert _lookup_outcome(held, ["A", "7"]) == ("value", ("A", "7"))


@pytest.mark.parametrize("spilling", [False, True])
def test_a_numeric_session_left_out_beside_text_ones_stops_nothing(spilling, tmp_path, monkeypatch):
    left_out = [_log_line(_request(7, model="m")), _log_line(_request(7, model=9))]
    lines = [_CLEAN_A, *_form_one("B"), *left_out]
    assert _agents_command(tmp_path, lines, "A") == (0, True)
    if spilling:
        _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["A", "B", "7"]) == ("value", ("A",))


@pytest.mark.parametrize("spilling", [False, True])
def test_numeric_sessions_beside_only_left_out_text_ones_keep_their_place(
    spilling, tmp_path, monkeypatch
):
    lines = [_log_line(_request(7, cost_usd=1)), *_form_one("B"), *_form_two("C")]
    assert _agents_command(tmp_path, lines, "7") == (0, True)
    if spilling:
        _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["B", "7", "C"]) == ("value", ("7",))


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize(
    "records",
    [
        [(1, {"model": "m"}), (True, {"model": 7})],
        [(1, {"agent": "clean"}), (True, {"model": "m"}), (True, {"model": 7})],
        [(1, {"model": "m"}), (1, {"model": 7}), (True, {"agent": "clean"})],
    ],
)
def test_an_asked_session_equal_in_python_to_an_unasked_one_is_judged_with_it(
    records, spilling, tmp_path, monkeypatch
):
    # `1` and `True` are one session to `agents`, which leaves both out for what either holds. The
    # asked id is judged by what the command shows, whichever of the two holds the bad row.
    lines = [_CLEAN_A, *(_log_line(_request(id_, cost_usd=1, **rest)) for id_, rest in records)]
    shown = tuple(s for s in ("1", "A") if _agents_command(tmp_path, lines, s) == (0, True))
    assert shown == ("A",)
    if spilling:
        _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["1", "A"]) == ("value", ("A",))
    assert _lookup_outcome(lines, ["True", "A"]) == ("value", ("A",))


@pytest.mark.parametrize("error,form", [(OverflowError, _form_one), (TypeError, _form_two)])
@pytest.mark.parametrize("spilling", [False, True])
def test_an_asked_rows_failure_beside_a_resource_only_failure_leaves_a_alone_in_the_answer(
    spilling, form, error, monkeypatch
):
    # The rows shared by the sessions on the resource are one group, which `agents` leaves out, and
    # that group's failure is no failure of the lookup: B is left out for its own rows and A, named
    # on its records, keeps its place. `error` names which form of B this is.
    if spilling:
        _spilling(monkeypatch)
    lines = [_CLEAN_A, *form("B"), _resource_only("m"), _resource_only(7)]
    assert _lookup_outcome(lines, ["A", "B"]) == ("value", ("A",))


@pytest.mark.parametrize("name", sorted(_REJECTED_KEYS))
@pytest.mark.parametrize("reverse", [False, True])
def test_rejected_rows_cross_scratch_under_equal_colliding_and_nan_keys(
    reverse, name, tmp_path, monkeypatch
):
    rejected = [
        _log_line(_request("B", run=run, model=model)) for run, model in _REJECTED_KEYS[name]
    ]
    filler = _many_rows(40, session="U")
    lines = [_CLEAN_A]
    for row in rejected[::-1] if reverse else rejected:
        lines += [row, *filler]
    assert _agents_command(tmp_path, lines, "B") == (0, False)
    assert _agents_command(tmp_path, lines, "A") == (0, True)
    _spilling(monkeypatch)
    assert _lookup_outcome(lines, ["A", "B"]) == ("value", ("A",))
