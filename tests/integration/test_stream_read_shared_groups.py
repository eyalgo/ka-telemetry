"""Verify stream read shared groups."""

from __future__ import annotations

from test_stream_read import (
    _CLEAN_A,
    _LEFT_OUT_FORMS,
    _MISSING,
    _SHARED_KEYS,
    _answers,
    _assert_survivor_answers,
    _bad_group_forms,
    _log_line,
    _overflowing,
    _request,
    _resource_records,
    _spilling,
    _stream_one,
    _stream_two,
    _text_and_number,
    collision_store,
    pytest,
)


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("one_line", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_stream_one_keeps_a_alone_beside_a_group_agents_leaves_out(
    reverse, one_line, spilling, capsys, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    _assert_survivor_answers(_stream_one(one_line=one_line, reverse=reverse), capsys)


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("one_line", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_stream_two_keeps_a_alone_beside_text_and_number_models(
    reverse, one_line, spilling, capsys, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    _assert_survivor_answers(_stream_two(one_line=one_line, reverse=reverse), capsys)


def test_a_clean_resource_only_session_still_matches(capsys):
    lines = [_CLEAN_A, *_resource_records("R", [_request(_MISSING, model="m", cost_usd=0.5)])]
    asks = {("A", "R"): ("A", "R"), ("R", "A"): ("R", "A"), ("R",): ("R",), ("A",): ("A",)}
    assert _answers(lines, asks, capsys) == {
        ask: (("value", answer), answer) for ask, answer in asks.items()
    }
    two = [
        *_resource_records("R", [_request(_MISSING, agent="x", cost_usd=0.5)]),
        *_resource_records("S", [_request(_MISSING, agent="y", cost_usd=0.5)]),
    ]
    assert _answers(two, {("R", "S"): ()}, capsys)[("R", "S")] == (("value", ("R", "S")), ("R", "S"))


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("form", sorted(_bad_group_forms()))
@pytest.mark.parametrize("bad_first", [False, True])
def test_a_rejected_shared_group_removes_every_resource_only_candidate(
    bad_first, form, spilling, capsys, monkeypatch
):
    # R is clean and under another agent than the failing S, so no row of R's own fails: the whole
    # group is left out for S's row, and R, named only on the resource, goes with it.
    if spilling:
        _spilling(monkeypatch)
    clean = _resource_records("R", [_request(_MISSING, agent="x", cost_usd=0.5)])
    bad = _resource_records("S", _bad_group_forms()[form])
    lines = [_CLEAN_A, *(bad + clean if bad_first else clean + bad)]
    asks = {("R",): (), ("A", "R"): ("A",), ("R", "A"): ("A",), ("A",): ("A",), ("S",): ()}
    assert _answers(lines, asks, capsys) == {
        ask: (("value", answer), answer) for ask, answer in asks.items()
    }


@pytest.mark.parametrize("form", ["cost", "model"])
@pytest.mark.parametrize("asked_first", [False, True])
def test_the_failure_split_across_asked_and_unasked_halves_still_rejects_the_group(
    form, asked_first, capsys
):
    # One agent, so R and S share a row, and neither half of it fails alone: the costs are 1e308
    # each, the models text and the number 7. R is asked and S is not.
    first = _request(_MISSING, agent="shared", cost_usd=1e308, model="m")
    second = _request(_MISSING, agent="shared", cost_usd=1e308 if form == "cost" else 1,
                      model="m" if form == "cost" else 7)
    asked_half = _resource_records("R", [first])
    other_half = _resource_records("S", [second])
    lines = [_CLEAN_A, *(asked_half + other_half if asked_first else other_half + asked_half)]
    asks = {("R",): (), ("A", "R"): ("A",), ("A",): ("A",)}
    assert _answers(lines, asks, capsys) == {
        ask: (("value", answer), answer) for ask, answer in asks.items()
    }


def test_a_whole_bad_group_that_is_unasked_removes_nothing_asked_by_record(capsys):
    lines = [_CLEAN_A, *_resource_records("S", _text_and_number(agent="bad"))]
    assert _answers(lines, {("A",): ()}, capsys)[("A",)] == (("value", ("A",)), ("A",))


def test_requests_naming_no_session_anywhere_take_nothing_from_a(capsys):
    for records in (_text_and_number(agent="anon"), _overflowing(agent="anon")):
        lines = [_CLEAN_A, *_resource_records(None, records)]
        assert _answers(lines, {("A",): ()}, capsys)[("A",)] == (("value", ("A",)), ("A",))


def test_a_left_out_for_its_own_costs_stays_left_out_beside_a_bad_group(capsys):
    group = _resource_records("R", _text_and_number(agent="bad"))
    own = [_log_line(_request("A", cost_usd=1e308)), _log_line(_request("A", cost_usd=1e308))]
    assert _answers([*own, *group], {("A",): (), ("A", "R"): ()}, capsys) == {
        ("A",): (("value", ()), ()),
        ("A", "R"): (("value", ()), ()),
    }
    zero = [_log_line(_request("A", cost_usd=0)), *group]
    assert _answers(zero, {("A",): ()}, capsys)[("A",)] == (("value", ("A",)), ("A",))
    numeric = [_log_line(_request(7, cost_usd=0.5)), *group]
    assert _answers(numeric, {("7",): (), ("7", "R"): ()}, capsys) == {
        ("7",): (("value", ("7",)), ("7",)),
        ("7", "R"): (("value", ("7",)), ("7",)),
    }


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("form", sorted(_LEFT_OUT_FORMS))
def test_a_failing_record_named_b_and_a_rejected_group_do_not_raise(
    form, spilling, capsys, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    lines = [_CLEAN_A, *_LEFT_OUT_FORMS[form]("B"), *_resource_records("R", _text_and_number())]
    assert _answers(lines, {("A", "B"): ()}, capsys)[("A", "B")] == (("value", ("A",)), ("A",))


def test_the_answer_holds_each_id_once_in_first_asked_order(capsys):
    lines = _stream_two()
    assert _answers(lines, {("R", "A", "R"): ()}, capsys)[("R", "A", "R")] == (
        ("value", ("A",)),
        ("A",),
    )
    clean = [
        _CLEAN_A,
        *_resource_records("R", [_request(_MISSING, agent="x", cost_usd=0.5)]),
        *_resource_records("S", [_request(_MISSING, agent="y", cost_usd=0.5)]),
    ]
    asks = {
        ("S", "R", "S", "A", "R", "nobody"): ("S", "R", "A"),
        ("A", "S", "A"): ("A", "S"),
        ("nobody", "R"): ("R",),
    }
    assert _answers(clean, asks, capsys) == {
        ask: (("value", answer), answer) for ask, answer in asks.items()
    }


@pytest.mark.parametrize("name", sorted(_SHARED_KEYS))
@pytest.mark.parametrize("unasked_late", [False, True])
def test_a_late_incompatible_row_after_eviction_still_rejects_the_group(
    name, unasked_late, capsys, monkeypatch
):
    # The shared rows pass a resident size of 2 before the row that fails reaches an earlier one,
    # so a late record meets a row that was written out; spilt and unspilt answers agree.
    padding_rows = [
        _log_line(_request(_MISSING, agent=f"filler-{n}", cost_usd=0.25),
                  resource={"session.id": "F"})
        for n in range(6)
    ]
    keyed = [
        _log_line(_request(_MISSING, run=run, model=model, cost_usd=1),
                  resource={"session.id": "S" if unasked_late else "R"})
        for run, model in _SHARED_KEYS[name]
    ]
    lines = [_CLEAN_A, keyed[0], *padding_rows, *keyed[1:]]
    clean = _resource_records("R", [_request(_MISSING, agent="x", cost_usd=0.5)])
    asks = {("A",): ("A",), ("A", "R"): ("A",), ("R",): ()}
    unspilt = _answers([*lines, *clean], asks, capsys)
    _spilling(monkeypatch)
    spilt = _answers([*lines, *clean], asks, capsys)
    assert spilt == unspilt
    assert {ask: found[1] for ask, found in spilt.items()} == asks


@pytest.mark.parametrize("form", ["cost", "model"])
def test_a_late_overflowing_or_incompatible_row_crosses_a_spill_from_asked_and_unasked(
    form, capsys, monkeypatch
):
    def late(session):
        first = _request(_MISSING, agent="late", cost_usd=1e308, model="m")
        second = _request(_MISSING, agent="late", cost_usd=1e308 if form == "cost" else 1,
                          model="m" if form == "cost" else 7)
        return first, second

    for second_session in ("R", "S"):
        first, second = late(second_session)
        padding_rows = [
            _log_line(_request(_MISSING, agent=f"filler-{n}", cost_usd=0.25),
                      resource={"session.id": "F"})
            for n in range(6)
        ]
        lines = [
            _CLEAN_A,
            *_resource_records("R", [first]),
            *padding_rows,
            *_resource_records(second_session, [second]),
            *_resource_records("R", [_request(_MISSING, agent="x", cost_usd=0.5)]),
        ]
        asks = {("A",): ("A",), ("A", "R"): ("A",), ("R",): ()}
        unspilt = _answers(lines, asks, capsys)
        _spilling(monkeypatch)
        assert _answers(lines, asks, capsys) == unspilt
        assert {ask: found[1] for ask, found in unspilt.items()} == asks
        monkeypatch.undo()


def test_a_late_cancellation_that_leaves_the_shared_row_valid_does_not_reject(capsys, monkeypatch):
    _spilling(monkeypatch)
    padding_rows = [
        _log_line(_request(_MISSING, agent=f"filler-{n}", cost_usd=0.25),
                  resource={"session.id": "F"})
        for n in range(6)
    ]
    lines = [
        _CLEAN_A,
        *_resource_records("R", [_request(_MISSING, agent="c", cost_usd=1e308, model="m")]),
        *padding_rows,
        *_resource_records("R", [_request(_MISSING, agent="c", cost_usd=-1e308, model="m")]),
    ]
    assert _answers(lines, {("A", "R"): ()}, capsys)[("A", "R")] == (
        ("value", ("A", "R")), ("A", "R")
    )
