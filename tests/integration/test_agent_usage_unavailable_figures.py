"""Verify agent usage unavailable figures."""

from __future__ import annotations

from test_agent_usage import (
    SUMMED_FIELDS,
    _COMPARE_LABELS,
    _compare_json,
    _compare_text,
    _figure_result,
    _figure_side,
    directory_named_logs,
    json,
    logs_link_into_mode_000_directory,
    metrics_is_a_directory,
    metrics_link_into_mode_000_directory,
    metrics_mode_000,
    mode_000_directory,
    mode_000_logs,
    pytest,
    stream_usage,
)


def test_default_render_is_the_strict_contract():
    result = _figure_result(_figure_side("x"), _figure_side("y"))
    assert stream_usage.render((), (), None, 0, result) == stream_usage.render(
        (), (), None, 0, result, omit_unaddable_totals=False
    )
    assert stream_usage.render_json((), (), None, 0, result) == stream_usage.render_json(
        (), (), None, 0, result, omit_unaddable_totals=False
    )
    # With every figure available the keyword changes nothing either.
    assert stream_usage.render((), (), None, 0, result) == stream_usage.render(
        (), (), None, 0, result, omit_unaddable_totals=True
    )
    assert stream_usage.render_json((), (), None, 0, result) == stream_usage.render_json(
        (), (), None, 0, result, omit_unaddable_totals=True
    )


@pytest.mark.parametrize("figure", SUMMED_FIELDS)
def test_default_render_raises_on_unavailable_comparison_value(figure):
    result = _figure_result(_figure_side("x", unavailable=(figure,)), _figure_side("y"))
    with pytest.raises(TypeError):
        stream_usage.render((), (), None, 0, result)
    with pytest.raises(TypeError):
        stream_usage.render_json((), (), None, 0, result)


def test_text_side_without_cost_prints_runs_only_first_line():
    result = _figure_result(_figure_side("x", unavailable=("cost_usd",)), _figure_side("y"))
    lines = _compare_text(result)
    assert lines[0] == "  x: runs=2"
    assert lines[1] == (
        "    totals:  input=30 output=20 cache_read=10 cache_creation=5 duration_ms=400"
    )
    assert lines[2] == (
        "    per run: input=15.00 output=10.00 cache_read=5.00 cache_creation=2.50 "
        "duration_ms=200.00"
    )
    assert "cost_usd=" not in lines[1] + lines[2]
    assert lines[3].startswith("  y: runs=2  mean_cost_per_run=0.750000  total_cost_usd=1.500000")
    assert not [line for line in lines if line.startswith(("  y - x", "  y / x"))]


@pytest.mark.parametrize("figure", [name for name in SUMMED_FIELDS if name != "cost_usd"])
def test_text_other_items_keep_order_and_single_spacing(figure):
    full = _compare_text(_figure_result(_figure_side("x"), _figure_side("y")))
    result = _figure_result(_figure_side("x", unavailable=(figure,)), _figure_side("y"))
    lines = _compare_text(result)
    label = _COMPARE_LABELS[figure]
    for shown, whole in ((lines[1], full[1]), (lines[2], full[2])):
        items = whole.split(":", 1)[1].strip().split(" ")
        kept = [item for item in items if not item.startswith(f"{label}=")]
        assert shown.split(":", 1)[1].strip() == " ".join(kept)
        assert f"{label}=" not in shown and "  " not in shown.split(":", 1)[1].strip()
    assert lines[0] == full[0] and lines[3:] == full[3:]


def test_text_non_cost_failure_leaves_cost_and_diff_lines():
    side = _figure_side("x", unavailable=("input_tokens",))
    lines = _compare_text(_figure_result(side, _figure_side("y")))
    assert lines[0] == "  x: runs=2  mean_cost_per_run=0.750000  total_cost_usd=1.500000"
    assert "  y - x = 0.250000" in lines and "  y / x = 2.000000" in lines


def test_text_invalid_mark_goes_with_its_omitted_item_only():
    counts = {"input_tokens": 2, "cost_usd": 1, "duration_ms": 3}
    side = _figure_side("x", unavailable=("input_tokens",), counts=counts)
    lines = _compare_text(_figure_result(side, _figure_side("y")))
    assert lines[0] == (
        "  x: runs=2  mean_cost_per_run=0.750000 (invalid: 1)  total_cost_usd=1.500000 (invalid: 1)"
    )
    assert "input" not in lines[1] and "(invalid: 2)" not in lines[1] + lines[2]
    assert lines[1].endswith("cost_usd=1.500000 (invalid: 1) duration_ms=400 (invalid: 3)")
    cost_gone = _figure_side("x", unavailable=("cost_usd",), counts=counts)
    lines = _compare_text(_figure_result(cost_gone, _figure_side("y")))
    assert lines[0] == "  x: runs=2"
    assert "(invalid: 1)" not in lines[1] + lines[2]
    assert lines[1].startswith("    totals:  input=30 (invalid: 2) output=20")


def test_json_side_figures_are_null_and_members_kept():
    today = _compare_json(_figure_result(_figure_side("x"), _figure_side("y")))
    side = _figure_side("x", unavailable=("cost_usd",))
    result = _figure_result(side, _figure_side("y"), diff=None, ratio=None)
    compared = _compare_json(result)
    assert list(compared) == list(today) and list(compared["a"]) == list(today["a"])
    assert compared["a"]["total_cost_usd"] is None and compared["a"]["mean_cost_per_run"] is None
    assert compared["a"]["totals"]["cost_usd"] is None
    assert compared["a"]["mean_per_run"]["cost_usd"] is None
    assert compared["a"]["totals"]["input_tokens"] == 30
    assert compared["diff"] is None and compared["ratio"] is None
    assert compared["b"] == today["b"]
    duration_gone = _figure_side("x", unavailable=("duration_ms",))
    other = _compare_json(_figure_result(duration_gone, _figure_side("y")))
    assert other["a"]["totals"]["duration_ms"] is None and other["a"]["total_cost_usd"] == 1.5
    assert other["diff"] == 0.25 and list(other["a"]["totals"]) == list(SUMMED_FIELDS)


def test_json_invalid_values_stay_as_they_were():
    counts = {"cost_usd": 1, "input_tokens": 2}
    side = _figure_side("x", unavailable=("cost_usd", "input_tokens"), counts=counts)
    compared = _compare_json(_figure_result(side, _figure_side("y"), diff=None, ratio=None))
    assert compared["a"]["invalid_values"] == counts
    assert list(compared["a"])[-2:] == ["mean_per_run", "invalid_values"]


def test_a_side_that_matched_nothing_still_reads_no_runs():
    cost_gone = _figure_side("y", unavailable=("cost_usd",))
    lines = _compare_text(_figure_result(None, cost_gone, diff=None, ratio=None))
    assert lines[0] == "  x: no runs" and lines[1] == "  y: runs=2"
    nothing_matched = _figure_result(None, _figure_side("y"), diff=None, ratio=None)
    assert _compare_json(nothing_matched)["a"] is None


def test_equal_a_and_b_values_each_print_their_own_side():
    result = stream_usage.CompareResult(
        "arm",
        "x",
        "x",
        _figure_side("x", unavailable=("cost_usd",)),
        _figure_side("x", unavailable=("input_tokens",)),
        None,
        None,
    )
    text = stream_usage.render((), (), None, 0, result, omit_unaddable_totals=True)
    lines = text.split("--compare arm x x:\n")[1].splitlines()
    assert lines[0] == "  x: runs=2"
    second = next(i for i, line in enumerate(lines[1:], 1) if line.startswith("  x:"))
    assert lines[second] == "  x: runs=2  mean_cost_per_run=0.750000  total_cost_usd=1.500000"
    assert "input=" in lines[1] and "input=" not in lines[second + 1]
    document = json.loads(
        stream_usage.render_json((), (), None, 0, result, omit_unaddable_totals=True)
    )
    assert document["compare"]["a"]["total_cost_usd"] is None
    assert document["compare"]["b"]["total_cost_usd"] == 1.5
    assert document["compare"]["b"]["totals"]["input_tokens"] is None
