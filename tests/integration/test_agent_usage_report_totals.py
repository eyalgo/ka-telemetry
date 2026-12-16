"""Verify agent usage report totals."""

from __future__ import annotations

from test_agent_usage import (
    _BIG_COST,
    _TOTAL_NOTICE,
    _cost_rows,
    _counted_row,
    _figure_side,
    _omitting_json,
    _omitting_text,
    _side_notice,
    _sides,
    _total_line,
    directory_named_logs,
    json,
    logs_link_into_mode_000_directory,
    math,
    metrics_is_a_directory,
    metrics_link_into_mode_000_directory,
    metrics_mode_000,
    mode_000_directory,
    mode_000_logs,
    pytest,
    stream_usage,
)


@pytest.mark.parametrize(
    "costs", [(), (0.25,), (0.5, 0.25), (math.inf,), (math.nan, 1.0)], ids=str
)
def test_default_render_prints_total_and_no_notice(costs):
    rows = _cost_rows(*costs)
    plain, omitting = stream_usage.render(rows, (), (), 0, None), _omitting_text(rows)
    assert plain == omitting and len(_total_line(plain)) == 1
    assert "left out of this report" not in plain
    document = stream_usage.render_json(rows, (), (), 0, None)
    assert document == stream_usage.render_json(rows, (), (), 0, None, omit_unaddable_totals=True)
    assert "totals_not_added_up" not in document
    for call in (stream_usage.render, stream_usage.render_json):
        with pytest.raises(OverflowError):
            call(_cost_rows(_BIG_COST, _BIG_COST), (), (), 0, None)


def test_total_that_cannot_be_added_is_left_out_in_text():
    rows = _cost_rows(_BIG_COST, _BIG_COST)
    lines = _omitting_text(rows).splitlines()
    assert lines[0] == "2 agent row(s), 0 unreadable line(s) skipped."
    assert lines[1] == _TOTAL_NOTICE
    assert not _total_line("\n".join(lines))
    for number, row in enumerate(rows):  # tied costs keep their arrival order
        alone = _omitting_text((row,)).splitlines()
        assert alone[1:3] == lines[2 + 2 * number : 4 + 2 * number]


def test_an_invalid_mark_goes_with_the_total_line_in_text_and_stays_in_json():
    rows = (_counted_row(cost_usd=_BIG_COST, counts={"cost_usd": 2}), *_cost_rows(_BIG_COST))
    assert "(invalid: 2)" not in "\n".join(_omitting_text(rows).splitlines()[0:2])
    assert not _total_line(_omitting_text(rows))
    assert _omitting_json(rows)["invalid_values"] == {"total_cost_usd": 2}


def test_total_that_cannot_be_added_is_null_in_json():
    rows = _cost_rows(_BIG_COST, _BIG_COST)
    document = _omitting_json(rows)
    assert list(document)[:3] == ["skipped_lines", "totals_not_added_up", "total_cost_usd"]
    assert document["totals_not_added_up"] == [
        {"compare_side": None, "figures_not_added_up": ["cost_usd"]}
    ]
    assert document["total_cost_usd"] is None
    for row, entry in zip(rows, document["rows"]):
        assert entry == _omitting_json((row,))["rows"][0]


def test_the_member_follows_the_leading_members_and_skipped_lines():
    document = _omitting_json(
        _cost_rows(_BIG_COST, _BIG_COST), skipped_metric_lines=3, metrics_state=None
    )
    keys = list(document)
    assert keys.index("totals_not_added_up") == keys.index("skipped_lines") + 1
    first = _omitting_text(_cost_rows(_BIG_COST, _BIG_COST), skipped_metric_lines=3).splitlines()
    assert first[1] == _TOTAL_NOTICE and "unreadable" in first[0]


def test_groups_are_ordered_total_then_a_then_b():
    rows = _cost_rows(_BIG_COST, _BIG_COST)
    result = _sides(
        _figure_side("x", unavailable=("cost_usd",)),
        _figure_side("y", unavailable=("input_tokens",)),
    )
    lines = _omitting_text(rows, result).splitlines()
    assert lines[1:4] == [
        _TOTAL_NOTICE,
        _side_notice("x", "cost_usd", cost=True),
        _side_notice("y", "input"),
    ]
    entries = _omitting_json(rows, result)["totals_not_added_up"]
    assert entries == [
        {"compare_side": None, "figures_not_added_up": ["cost_usd"]},
        {"compare_side": "x", "figures_not_added_up": ["cost_usd"]},
        {"compare_side": "y", "figures_not_added_up": ["input_tokens"]},
    ]
    same = _sides(
        _figure_side("x", unavailable=("cost_usd",)),
        _figure_side("x", unavailable=("duration_ms",)),
        b_value="x",
    )
    entries = _omitting_json((), same)["totals_not_added_up"]
    assert [entry["compare_side"] for entry in entries] == ["x", "x"]
    assert [e["figures_not_added_up"] for e in entries] == [["cost_usd"], ["duration_ms"]]
    named = [line for line in _omitting_text((), same).splitlines() if "--compare side" in line]
    assert len(named) == 2


def test_notice_names_the_side_by_value_and_its_figures_in_field_order():
    side = _figure_side("x", unavailable=("duration_ms", "input_tokens", "cost_usd"))
    result = _sides(side, _figure_side("y"))
    lines = _omitting_text((), result).splitlines()
    assert lines[1] == _side_notice("x", "input, cost_usd, duration_ms", cost=True)
    no_cost = _sides(_figure_side("x", unavailable=("output_tokens", "cache_read_tokens")), None)
    assert _omitting_text((), no_cost).splitlines()[1] == _side_notice(
        "x", "output, cache_read"
    )
    entry = _omitting_json((), result)["totals_not_added_up"][0]
    assert entry["figures_not_added_up"] == ["input_tokens", "cost_usd", "duration_ms"]


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan], ids=repr)
def test_a_total_that_adds_to_a_single_nonfinite_value_prints(value):
    rows = _cost_rows(value, 0.5)
    for output in (_omitting_text(rows), stream_usage.render(rows, (), (), 0, None)):
        assert _total_line(output) == [f"Total cost_usd: {value:.6f}"]
        assert "left out of this report" not in output
    document = _omitting_json(rows)
    assert "totals_not_added_up" not in document
    assert repr(document["total_cost_usd"]) == repr(value)


def test_opposite_infinities_leave_the_total_out():
    rows = _cost_rows(math.inf, -math.inf)
    text = _omitting_text(rows)
    assert text.splitlines()[1] == _TOTAL_NOTICE and not _total_line(text)
    assert "cost_usd=inf" in text and "cost_usd=-inf" in text
    document = _omitting_json(rows)
    assert document["total_cost_usd"] is None and document["totals_not_added_up"]


def test_integer_cost_total_too_large_to_print():
    rows = _cost_rows(10**308, 10**308)
    text = _omitting_text(rows)
    assert text.splitlines()[1] == _TOTAL_NOTICE and not _total_line(text)
    document = _omitting_json(rows)
    assert document["total_cost_usd"] == 2 * 10**308 and type(document["total_cost_usd"]) is int
    assert "totals_not_added_up" not in document
    with pytest.raises(OverflowError):
        stream_usage.render(rows, (), (), 0, None)
    assert json.loads(stream_usage.render_json(rows, (), (), 0, None)) == document


def test_total_is_added_in_the_order_the_report_lists_it():
    assert math.fsum([_BIG_COST, -_BIG_COST, _BIG_COST]) == _BIG_COST  # that order would add up
    ranked = _cost_rows(_BIG_COST, -_BIG_COST, _BIG_COST)  # the report lists the larger first
    text = _omitting_text(ranked)
    assert text.splitlines()[1] == _TOTAL_NOTICE and not _total_line(text)
    assert _omitting_json(ranked)["total_cost_usd"] is None
    assert _total_line(_omitting_text(_cost_rows(_BIG_COST, -_BIG_COST))) == [
        "Total cost_usd: 0.000000"
    ]


@pytest.mark.parametrize(
    "costs",
    [(), (0.5,), (_BIG_COST, _BIG_COST), (math.inf, -math.inf), (math.inf,), (10**308, 10**308)],
    ids=["none", "finite", "overflow", "opposite infinities", "one infinity", "integer 10**308"],
)
def test_total_and_notice_are_decided_together(costs):
    rows = _cost_rows(*costs)
    text, document = _omitting_text(rows), _omitting_json(rows)
    assert bool(_total_line(text)) != (_TOTAL_NOTICE in text.splitlines())
    named = any(e["compare_side"] is None for e in document.get("totals_not_added_up", []))
    if costs == (10**308, 10**308):
        # The whole number prints in JSON though the text cannot: the two forms differ, once each.
        assert not _total_line(text) and not named and document["total_cost_usd"] is not None
    else:
        assert (document["total_cost_usd"] is None) == named


def test_no_rows_gives_no_notice():
    assert "left out" not in _omitting_text(())
    assert _omitting_json(())["total_cost_usd"] == 0
    assert "totals_not_added_up" not in _omitting_json(())
