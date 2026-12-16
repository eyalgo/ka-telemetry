"""Verify agent usage metric shapes."""

from __future__ import annotations

from test_agent_usage import (
    _ARRAY_PLACES_WITH_ENTRIES,
    _BAD_KEYS,
    _JSON_KINDS,
    _METRIC_PLACES,
    _attr,
    _bad_attr,
    _cost_datapoint,
    _cost_export,
    _cost_metric_of,
    _export_of,
    _is_counted,
    _parsed,
    directory_named_logs,
    logs_link_into_mode_000_directory,
    metrics_is_a_directory,
    metrics_link_into_mode_000_directory,
    metrics_mode_000,
    mode_000_directory,
    mode_000_logs,
    pytest,
    stream_usage,
)


@pytest.mark.parametrize("value", _JSON_KINDS, ids=repr)
@pytest.mark.parametrize("place", _METRIC_PLACES)
def test_each_metrics_place_holding_a_wrong_kind_container_counts_the_line_once(place, value):
    parsed = _parsed(_cost_export({place: value}))

    if _is_counted(place, value):
        assert parsed.lines.points == ()
        assert parsed.lines.skipped == 1
    else:
        # Read as before: no skip. Only a place read as empty leaves the datapoint itself out.
        assert parsed.lines.skipped == 0
        assert len(parsed.lines.points) == (1 if place == "attributes" else 0)
    assert parsed.invalid_cost_values_by_session == {}


@pytest.mark.parametrize("value", [5, True, "x", [1], 1.5], ids=repr)
def test_a_cost_metric_whose_sum_is_a_nonempty_string_or_array_is_skipped_whole(value):
    parsed = _parsed(_cost_export({"sum": value}))

    assert parsed.lines.points == ()
    assert parsed.lines.skipped == 1


def test_a_resource_metrics_of_five_is_skipped_whole():
    line = '{"signal": "metrics", "body": {"resourceMetrics": 5}}'

    parsed = stream_usage._parse_metric_lines([line])

    assert parsed.lines.points == ()
    assert parsed.lines.skipped == 1
    assert stream_usage.read_metric_lines([line]) == ()


@pytest.mark.parametrize("bad_key", _BAD_KEYS, ids=repr)
def test_a_cost_datapoint_attribute_key_that_is_an_array_or_object_skips_the_line(bad_key):
    parsed = _parsed(_cost_export({"attributes": [_attr("session.id", "s1"), _bad_attr(bad_key)]}))

    assert parsed.lines.points == ()
    assert parsed.lines.skipped == 1
    assert parsed.invalid_cost_values_by_session == {}


@pytest.mark.parametrize("bad_key", _BAD_KEYS, ids=repr)
def test_a_valid_cost_point_before_or_after_a_bad_key_is_dropped_with_the_line(bad_key):
    good = _cost_datapoint("good", 1.0)
    bad = {**_cost_datapoint("bad", 2.0), "attributes": [_bad_attr(bad_key)]}
    for body in (
        _export_of([_cost_metric_of(good, bad, good)]),
        _export_of([_cost_metric_of(good), _cost_metric_of(bad), _cost_metric_of(good)]),
        _export_of([_cost_metric_of(good)], [_cost_metric_of(bad)], [_cost_metric_of(good)]),
    ):
        parsed = _parsed(body)

        assert parsed.lines.points == ()
        assert parsed.lines.skipped == 1


@pytest.mark.parametrize("defect", ["key", "container"])
def test_a_rejected_metrics_line_leaks_no_invalid_cost_count(defect):
    invalid = {**_cost_datapoint("sid-1", 1.0), "asDouble": "not a number"}
    control = _parsed(_export_of([_cost_metric_of(invalid)]))
    assert control.invalid_cost_values_by_session == {"sid-1": 1}

    if defect == "key":
        broken = _cost_metric_of({**_cost_datapoint("sid-2", 1.0), "attributes": [_bad_attr([])]})
    else:
        broken = {"name": "claude_code.cost.usage", "sum": 5}
    parsed = _parsed(_export_of([_cost_metric_of(invalid), broken]))

    assert parsed.lines.skipped == 1
    assert parsed.lines.points == ()
    assert parsed.invalid_cost_values_by_session == {}


def test_several_defects_on_one_metrics_line_count_one():
    bad_key = {**_cost_datapoint("s", 1.0), "attributes": [_bad_attr({}), _bad_attr([])]}
    body = {
        "resourceMetrics": [
            {"scopeMetrics": 5},
            {"scopeMetrics": [{"metrics": 7}, {"metrics": [_cost_metric_of(bad_key)]}]},
            {"scopeMetrics": [{"metrics": [{"name": "claude_code.cost.usage", "sum": "x"}]}]},
        ]
    }

    parsed = _parsed(body)

    assert parsed.lines.points == ()
    assert parsed.lines.skipped == 1


def test_a_defect_in_a_later_sibling_removes_the_earlier_valid_sibling():
    good = _cost_datapoint("good", 1.0)
    for later in (
        {"scopeMetrics": 5},
        {"scopeMetrics": [{"metrics": 5}]},
        {"scopeMetrics": [{"metrics": [{"name": "claude_code.cost.usage", "sum": 5}]}]},
        {
            "scopeMetrics": [
                {"metrics": [{"name": "claude_code.cost.usage", "sum": {"dataPoints": 5}}]}
            ]
        },
    ):
        earlier = _export_of([_cost_metric_of(good)])["resourceMetrics"][0]
        body = {"resourceMetrics": [earlier, later]}

        parsed = _parsed(body)

        assert parsed.lines.points == ()
        assert parsed.lines.skipped == 1


@pytest.mark.parametrize("key", [7, 1.5, True, False, "plain", ""], ids=repr)
def test_a_cost_datapoint_attribute_key_that_is_a_number_boolean_or_string_is_read_as_before(key):
    attributes = [_attr("session.id", "s1"), {"key": key, "value": {"stringValue": "x"}}]
    parsed = _parsed(_cost_export({"attributes": attributes}))

    assert parsed.lines.skipped == 0
    (point,) = parsed.lines.points
    assert point.attrs == {"session.id": "s1", key: "x"}


@pytest.mark.parametrize(
    "entry",
    [None, 5, "x", [], {"value": {"stringValue": "v"}}, {"key": None}],
    ids=repr,
)
def test_cost_point_attributes_with_a_non_object_or_keyless_entry_count_the_line(entry):
    good = _cost_datapoint("good", 1.0)
    bad = {**_cost_datapoint("bad", 2.0), "attributes": [_attr("session.id", "bad"), entry]}
    for body in (
        _cost_export({"attributes": [_attr("session.id", "s1"), entry]}),
        _export_of([_cost_metric_of(good, bad, good)]),
        _export_of([_cost_metric_of(good)], [_cost_metric_of(bad)]),
    ):
        parsed = _parsed(body)

        assert parsed.lines.points == ()
        assert parsed.lines.skipped == 1
        assert parsed.invalid_cost_values_by_session == {}


def test_a_bad_sibling_removes_earlier_good_points_and_invalid_value_counts():
    invalid = {**_cost_datapoint("sid-1", 1.0), "asDouble": "not a number"}
    good = _cost_datapoint("good", 1.0)
    for later in ({"scopeMetrics": [None]}, {"scopeMetrics": [{"metrics": [0]}]}):
        earlier = _export_of([_cost_metric_of(invalid, good)])["resourceMetrics"][0]

        parsed = _parsed({"resourceMetrics": [earlier, later]})

        assert parsed.lines.points == ()
        assert parsed.lines.skipped == 1
        assert parsed.invalid_cost_values_by_session == {}


@pytest.mark.parametrize("entry", [5, None, "x", []], ids=repr)
@pytest.mark.parametrize("place", _ARRAY_PLACES_WITH_ENTRIES)
def test_a_non_object_entry_at_each_metrics_array_place_counts_the_line_once(place, entry):
    for entries in ([entry], [entry, entry]):
        base = _cost_export()
        holder = {
            "resourceMetrics": base,
            "scopeMetrics": base["resourceMetrics"][0],
            "metrics": base["resourceMetrics"][0]["scopeMetrics"][0],
            "dataPoints": base["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]["sum"],
        }[place]
        holder[place] = [*holder[place], *entries]

        parsed = _parsed(base)

        assert parsed.lines.points == ()
        assert parsed.lines.skipped == 1


def test_null_absent_and_empty_metrics_containers_are_not_counted():
    cost = _cost_metric_of(_cost_datapoint("s1", 1.0))
    bodies = [
        {"resourceMetrics": None},
        {"resourceMetrics": []},
        {"note": 1},
        {"resourceMetrics": [{}]},
        {"resourceMetrics": [{"scopeMetrics": None}]},
        {"resourceMetrics": [{"scopeMetrics": []}]},
        {"resourceMetrics": [{"scopeMetrics": [{}]}]},
        {"resourceMetrics": [{"scopeMetrics": [{"metrics": None}]}]},
        {"resourceMetrics": [{"scopeMetrics": [{"metrics": []}]}]},
        _export_of([{"name": "claude_code.cost.usage"}]),
        _export_of([{"name": "claude_code.cost.usage", "sum": None}]),
        _export_of([{"name": "claude_code.cost.usage", "sum": {}}]),
        _export_of([{"name": "claude_code.cost.usage", "sum": {"dataPoints": None}}]),
        _export_of([{"name": "claude_code.cost.usage", "sum": {"dataPoints": []}}]),
        _export_of([cost]),
    ]

    parsed = _parsed(*bodies)

    assert parsed.lines.skipped == 0
    assert len(parsed.lines.points) == 1


@pytest.mark.parametrize("bad", [{"sum": 5}, {"sum": "x"}, {"sum": [1]}, {"sum": True}], ids=repr)
def test_a_non_cost_metric_with_sum_five_or_a_bad_key_is_walked_past(bad):
    other = {"name": "other", **bad}
    other_with_bad_key = {
        "name": "other",
        "sum": {"dataPoints": [{**_cost_datapoint("o", 1.0), "attributes": [_bad_attr([])]}]},
    }
    cost = _cost_metric_of(_cost_datapoint("s1", 1.0))
    for metrics in ([other, cost], [cost, other], [other_with_bad_key, cost]):
        parsed = _parsed(_export_of(metrics))

        assert parsed.lines.skipped == 0
        assert [point.attrs["session.id"] for point in parsed.lines.points] == ["s1"]


@pytest.mark.parametrize("entry", [5, None, "x", [], 1.5, True], ids=repr)
def test_non_object_entries_and_keyless_attributes_count_the_line_and_odd_values_do_not(entry):
    good_point = _cost_datapoint("s1", 1.0)
    keyless = {
        **_cost_datapoint("s2", 3.0),
        "attributes": [{"value": {"stringValue": "v"}}],
    }
    odd_value = {
        **_cost_datapoint("s3", 4.0),
        "attributes": [{"key": "a", "value": 7}, {"key": "b"}],
    }
    body = {
        "resourceMetrics": [
            entry,
            {"scopeMetrics": [entry, {"metrics": [entry, _cost_metric_of(entry, good_point)]}]},
        ]
    }

    counted = _parsed(body)
    keyless_point = _parsed(_export_of([_cost_metric_of(good_point, keyless)]))
    odd = _parsed(_export_of([_cost_metric_of(good_point, odd_value)]))

    assert counted.lines.skipped == 1 and counted.lines.points == ()
    assert keyless_point.lines.skipped == 1 and keyless_point.lines.points == ()
    assert odd.lines.skipped == 0
    assert [point.value for point in odd.lines.points] == [1.0, 4.0]


@pytest.mark.parametrize("attributes", [{}, {"a": 1}, "x", "", 0, False, None], ids=repr)
def test_another_metrics_bad_sum_or_resource_and_non_list_point_attributes_keep_their_base_result(
    attributes,
):
    other = {"name": "other", "sum": 5}
    other_entries = {"name": "other", "sum": {"dataPoints": [5, None]}}
    cost = _cost_metric_of({**_cost_datapoint("s1", 1.0), "attributes": attributes})
    body = _export_of([other, other_entries, cost])
    body["resourceMetrics"][0]["resource"] = {"attributes": [5, {"value": 1}]}

    parsed = _parsed(body)
    no_cost_point = _parsed(_export_of([other, {"name": "unrelated"}]))

    assert parsed.lines.skipped == 0
    assert len(parsed.lines.points) == 1
    assert no_cost_point.lines.skipped == 0 and no_cost_point.lines.points == ()


@pytest.mark.parametrize("resource", [5, True, "x", [1], {"attributes": [_bad_attr([])]}], ids=repr)
def test_a_resource_attribute_of_a_metrics_line_is_not_read(resource):
    body = _cost_export()
    body["resourceMetrics"][0]["resource"] = resource

    parsed = _parsed(body)

    assert parsed.lines.skipped == 0
    assert len(parsed.lines.points) == 1
