"""Verify stream read session overflow."""

from __future__ import annotations

from test_stream_read import (
    _LinePort,
    _MISSING,
    _RECOVERABLE_BLOCKERS,
    _STREAM,
    _ScanBreaks,
    _UNHASHABLE,
    _WatchedFiles,
    _WatchedFilesOver,
    _form_one_oracle,
    _kind,
    _log_line,
    _lookup_outcome,
    _lookup_over,
    _request,
    _rows_costing,
    _spilling,
    _stream_read,
    collision_store,
    pytest,
    random,
    stream_usage,
)


def test_two_rows_that_overflow_their_combined_cost_leave_the_session_out():
    assert _lookup_over(_LinePort(_rows_costing("A", 1e308, 1e308)), ["A"]) == ()


def test_only_the_overflowing_session_is_left_out_of_a_mixed_ask():
    lines = [*_rows_costing("A", 1e308, 1e308), _log_line(_request("C"))]
    assert _lookup_over(_LinePort(lines), ["A", "C"]) == ("C",)
    assert _lookup_over(_LinePort(lines), ["C", "A"]) == ("C",)


def test_an_overflowing_session_asked_twice_or_beside_a_missing_id_keeps_the_order_of_the_rest():
    lines = [
        _log_line(_request("B")),
        *_rows_costing("A", 1e308, 1e308),
        _log_line(_request("C")),
    ]
    asked = ["C", "A", "nobody", "B", "A", "C"]
    assert _lookup_over(_LinePort(lines), asked) == ("C", "B")


@pytest.mark.parametrize("seed", range(6))
def test_rows_of_1e308_1e308_and_minus_1e308_are_form_one_in_every_arrival_order(seed):
    costs = [1e308, 1e308, -1e308]
    random.Random(seed).shuffle(costs)
    assert _lookup_over(_LinePort(_rows_costing("A", *costs)), ["A"]) == ()


def test_a_net_total_that_would_cancel_does_not_hide_the_overflow():
    # The ranked order meets both large costs before the negative one, so the sum overflows on the
    # way even though the total is within range.
    assert _lookup_over(_LinePort(_rows_costing("A", -1e308, 1e308, 1e308)), ["A"]) == ()


def test_an_unasked_session_overflowing_across_rows_does_not_change_the_asked_answer():
    lines = [_log_line(_request("A")), *_rows_costing("B", 1e308, 1e308)]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize(
    "costs",
    [
        pytest.param([2**70, 2**70, 2**70], id="large integers"),
        pytest.param([1e300, 1e300, 1e300], id="finite floats"),
        pytest.param([1e308, -1e308, 1e308 / 2], id="relief before the overflow"),
        pytest.param([0, 0, 0], id="zeros"),
        pytest.param([-1e308, 1e308, -1e300], id="negatives met after the largest cost"),
        pytest.param([0.1] * 50, id="many small"),
        pytest.param([3, 2, 1.5, 1, 0.5], id="mixed integers and floats"),
    ],
)
def test_costs_that_combine_keep_the_session(costs):
    ascending = sorted(costs)
    for order in (costs, ascending, ascending[::-1]):
        assert _lookup_over(_LinePort(_rows_costing("A", *order)), ["A"]) == ("A",)


def test_a_token_field_overflowing_across_rows_is_not_form_one():
    lines = [
        _log_line(_request("A", agent=f"worker-{n}", input_tokens=1e308)) for n in range(2)
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_cost_that_overflows_beside_a_row_with_a_number_model_leaves_the_session_out():
    # `agents` shows a row whose single model is a number, so that row stops nothing: it leaves the
    # session out for its two costs, as it does with no such row (CP-849).
    lines = [*_rows_costing("A", 1e308, 1e308), _log_line(_request("A", agent="x", model=7))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


def test_a_cost_too_large_for_a_float_in_a_row_is_not_form_one():
    lines = _rows_costing("A", 10**400, 10**400)
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize("spilling", [False, True])
def test_whole_number_costs_whose_total_is_too_large_to_print_leave_the_session_out(
    spilling, monkeypatch
):
    # Each row's cost prints as a float and so do the zero costs, but the two whole numbers add up
    # past the largest float, so the total line `agents` prints under the rows cannot be written:
    # the session's costs do not combine (CP-717).
    if spilling:
        _spilling(monkeypatch)
    lines = _rows_costing("A", 10**308, 10**308)
    assert _lookup_over(_LinePort(lines), ["A"]) == ()
    assert _lookup_over(_LinePort([*lines, _log_line(_request("C"))]), ["A", "C"]) == ("C",)


@pytest.mark.parametrize("blocker", _RECOVERABLE_BLOCKERS)
def test_a_blocker_agents_recovers_from_leaves_an_overflowing_session_out(blocker):
    # `agents` leaves `C` out, or reads its key past, and finishes: it then leaves `A` out for its
    # costs, so `A` gets no pointer (CP-849, the two cases the owner ruled and their kin).
    lines = [*_rows_costing("A", 1e308, 1e308), *blocker]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()
    assert _lookup_over(_LinePort([*blocker, *lines]), ["A"]) == ()


@pytest.mark.parametrize(
    "blocker, asked",
    [
        pytest.param(
            [_log_line(_request("C", cost_usd=10**400))],
            ["A"],
            id="an unasked cost too large for a float",
        ),
        pytest.param(
            [_log_line(_request("D", cost_usd=10**400))],
            ["A", "D"],
            id="another asked session's cost too large for a float",
        ),
    ],
)
def test_a_blocker_elsewhere_on_the_stream_keeps_an_overflowing_sessions_old_answer(
    blocker, asked
):
    # `agents` stops on the blocker for every session it is asked about, so it stops for `A` with
    # `A`'s costs set to zero as well: `A` fails CP-717 (ii), is not form one, and keeps the
    # answer the lookup gave before this change (CP-719).
    lines = [*_rows_costing("A", 1e308, 1e308), *blocker]
    assert _lookup_over(_LinePort(lines), asked) == tuple(asked)
    assert _lookup_over(_LinePort([*blocker, *lines]), asked) == tuple(asked)


def test_an_unasked_structured_key_and_overflow_beside_an_unasked_structured_model_leave_a_out():
    # `C`'s key is read past and its costs overflow, so `agents` leaves `C` out and finishes, and
    # `B`'s list model is read past too: `agents` then leaves `A` out for its costs.
    lines = [
        *_rows_costing("A", 1e308, 1e308),
        _log_line(_request("C", run=_UNHASHABLE, model=_MISSING)),
        _log_line(_request("C", cost_usd=1e308)),
        _log_line(_request("C", cost_usd=1e308)),
        _log_line(_request("B", model={"stringValue": ["m"]})),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


@pytest.mark.parametrize(
    "lines, error",
    [
        pytest.param(
            [_log_line(_request("A", cost_usd=1e308)), _log_line(_request("A", cost_usd=1e308))],
            OverflowError,
            id="a same-row pair",
        ),
        pytest.param(
            [_log_line(_request("A", model="m")), _log_line(_request("A", model=1))],
            TypeError,
            id="a text and a number model in a row",
        ),
    ],
)
def test_an_asked_rows_own_failure_leaves_only_its_session_out(lines, error):
    # `error` is what building the row raises on its own; `agents` leaves the session out for it.
    beside = [*_rows_costing("A", 1e308, 1e308), _log_line(_request("C"))]
    assert _lookup_over(_LinePort([*beside, *lines]), ["A", "C"]) == ("C",)
    with pytest.raises(error):
        stream_usage.agent_rows(stream_usage.read_log_lines(list(lines)).records, ())


def test_a_stream_holding_both_forms_answers_the_clean_session_alone():
    lines = [
        *_rows_costing("A", 1e308, 1e308),
        _log_line(_request("C")),
        _log_line(_request("B", model=_UNHASHABLE)),
    ]
    assert _lookup_over(_LinePort(lines), ["A", "C"]) == ("C",)


@pytest.mark.parametrize("spilling", [False, True])
def test_the_ranked_order_decides_form_one_with_and_without_a_spill(spilling, monkeypatch):
    if spilling:
        _spilling(monkeypatch)
    filler = [_log_line(_request("A", agent=f"small-{n}", cost_usd=0.25)) for n in range(20)]
    over = _rows_costing("A", 1e308, 1e308)
    relieved = _rows_costing("A", 1e308, -1e308, 1e308 / 4)
    assert _lookup_over(_LinePort([*filler, *over]), ["A"]) == ()
    assert _lookup_over(_LinePort([*over, *filler]), ["A"]) == ()
    assert _lookup_over(_LinePort([*filler, *relieved]), ["A"]) == ("A",)


def test_equal_costs_rank_in_the_order_their_rows_were_first_seen(monkeypatch):
    # Two rows tie on cost, and the stable ranking keeps the earlier row first; the sum is the same
    # either way here, so the ties must not change the answer when the store is spilled.
    _spilling(monkeypatch)
    lines = [
        *_rows_costing("A", 1e308, 1.0, 1e308, 1.0, -1e308, 1e308 / 8),
        *[_log_line(_request("A", agent=f"pad-{n}", cost_usd=1.0)) for n in range(10)],
    ]
    assert _lookup_outcome(lines, ["A"]) == _form_one_oracle(lines, ["A"])


def test_the_lookup_equals_the_agents_ranked_total_whatever_the_working_set(monkeypatch):
    generator = random.Random(7)
    costs = [1e308, -1e308, 0.5, 1, 2**64, "inf", "-inf", 0, 1e308 / 2, 10**400]
    models = ["a", 1, "b"]
    for resident in (1, 2, 3, 64):
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
        for _ in range(200):
            lines = []
            for _ in range(generator.randint(1, 10)):
                session = generator.choice(["A", "A", "C"])
                # Only the asked session's models vary: another session's would be form two. And
                # another session's costs are ones `agents` cannot leave it out for, bar the one
                # too large for a float that stops it: a session left out beside is left alone
                # in `test_an_overflowing_session_beside_an_unasked_blocker_agents_recovers_...`.
                varied = session == "A" and generator.random() < 0.15
                cost = generator.choice(costs if session == "A" else [0.5, 1, 0, 10**400])
                lines.append(
                    _log_line(
                        _request(
                            session,
                            agent=f"agent-{generator.randint(0, 4)}",
                            model=generator.choice(models) if varied else "m",
                            cost_usd=cost,
                        )
                    )
                )
            for asked in (["A"], ["C", "A"], ["A", "C", "nobody"]):
                got, want = _lookup_outcome(lines, asked), _form_one_oracle(lines, asked)
                assert _kind(got) == _kind(want) and (got[0] == "raised" or got == want), (
                    resident,
                    lines,
                    asked,
                    got,
                    want,
                )


def test_a_failure_while_the_row_costs_spill_leaves_no_match_and_no_scratch(monkeypatch):
    import sqlite3

    real = sqlite3.connect

    def refuse_costs(path, *args, **kwargs):
        if str(path).endswith("costs.db"):
            raise sqlite3.OperationalError("costs refused")
        return real(path, *args, **kwargs)

    _spilling(monkeypatch)
    files = _WatchedFiles()
    lines = [_log_line(_request("A", agent=f"agent-{n}", cost_usd=0.5)) for n in range(30)]
    monkeypatch.setattr(sqlite3, "connect", refuse_costs)
    with pytest.raises(sqlite3.OperationalError, match="costs refused"):
        stream_usage.agent_session_matches(
            ("A",), stream_usage.Reader(files=_WatchedFilesOver(files, lines), directory=_STREAM)
        )
    assert files.directories and not any(path.exists() for path in files.directories)


def test_a_failure_while_the_row_costs_are_scanned_leaves_no_pointer_and_no_scratch(
    monkeypatch, capsys
):
    # CP-723 and E12: the ordered scan fails part way through, after a session's first cost was
    # read and before the session that overflows is reached, so a pointer can escape only if a
    # partial scan is published.
    import sqlite3

    from ka_telemetry import transcript_notes

    real = sqlite3.connect

    def breaking_scan(path, *args, **kwargs):
        database = real(path, *args, **kwargs)
        return _ScanBreaks(database) if str(path).endswith("costs.db") else database

    _spilling(monkeypatch)
    lines = [
        *[_log_line(_request("A", agent=f"agent-{n}", cost_usd=0.5)) for n in range(6)],
        *_rows_costing("C", 1e308, 1e308),
    ]
    monkeypatch.setattr(sqlite3, "connect", breaking_scan)
    files = _WatchedFiles()
    reader = stream_usage.Reader(files=_WatchedFilesOver(files, lines), directory=_STREAM)
    with pytest.raises(sqlite3.OperationalError, match="scan broke"):
        stream_usage.agent_session_matches(("A", "C"), reader)
    capsys.readouterr()
    assert transcript_notes.matched_sessions(["A", "C"], reader) == ()
    assert capsys.readouterr() == ("", "")
    assert files.directories and not any(path.exists() for path in files.directories)


def test_the_row_costs_of_asked_rows_need_no_state_that_grows_with_their_number():
    import tracemalloc

    def peak(count):
        lines = [
            _log_line(_request("A", agent=f"agent-{n}", cost_usd=float(n % 97)))
            for n in range(count)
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
