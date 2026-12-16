"""Stored-log decoding characterization with the established assertion bodies."""

from __future__ import annotations

import json
import pytest

from ka_telemetry import stream_usage
from test_agent_usage import (
    CAPTURED_LOGS_LINE,
    _ABSENT,
    _ACCEPTED_CASES,
    _BAD_KEYS,
    _BAD_LINE,
    _BAD_OTHER,
    _CONTAINER_PLACES,
    _GOOD_A,
    _GOOD_B,
    _LOG_ATTRIBUTE_PLACES,
    _MEASURED_LINE,
    _ODD_ATTRIBUTE_ENTRIES,
    _STRAY_ENTRIES,
    _USABLE_REQUEST,
    _USABLE_SUBAGENT,
    _WRONG_KIND_CASES,
    _attr,
    _bad_attr,
    _body_line,
    _good_entry,
    _line_of,
    _records_expected_with,
    _resource_of,
    _shaped_export,
    _shaped_line,
    _usable_record,
)


class TestReadLogLines:
    def test_reads_the_real_capture_into_three_records(self):
        result = stream_usage.read_log_lines([json.dumps(CAPTURED_LOGS_LINE)])
        assert len(result.records) == 3
        assert result.skipped == 0

    def test_the_api_request_record_decodes_its_typed_fields_correctly(self):
        result = stream_usage.read_log_lines([json.dumps(CAPTURED_LOGS_LINE)])
        api_request = next(
            r for r in result.records if r.record_attrs.get("event.name") == "api_request"
        )
        assert api_request.record_attrs["cost_usd"] == 0.2164645
        assert api_request.record_attrs["input_tokens"] == 32
        assert api_request.record_attrs["session.id"] == "41a62ae0-6d62-47b0-a0b5-3614fe3411d6"

    def test_the_resource_attributes_are_carried_on_every_record_from_that_body(self):
        result = stream_usage.read_log_lines([json.dumps(CAPTURED_LOGS_LINE)])
        for record in result.records:
            assert record.resource_attrs["service.name"] == "claude-code"

    def test_a_line_that_is_not_json_is_skipped_and_counted(self):
        result = stream_usage.read_log_lines(["not json at all {"])
        assert result.records == ()
        assert result.skipped == 1

    def test_a_line_whose_outer_object_has_no_body_is_skipped_and_counted(self):
        result = stream_usage.read_log_lines([json.dumps({"signal": "logs"})])
        assert result.records == ()
        assert result.skipped == 1

    def test_a_line_whose_body_is_an_empty_object_is_skipped_and_counted(self):
        result = stream_usage.read_log_lines([json.dumps({"signal": "logs", "body": {}})])
        assert result.records == ()
        assert result.skipped == 1

    def test_a_blank_line_is_neither_a_record_nor_a_skip(self):
        result = stream_usage.read_log_lines(["", "   "])
        assert result.records == ()
        assert result.skipped == 0

    def test_one_bad_line_never_stops_the_read_of_the_rest(self):
        result = stream_usage.read_log_lines(["garbled", json.dumps(CAPTURED_LOGS_LINE)])
        assert len(result.records) == 3
        assert result.skipped == 1

    def test_an_empty_list_of_lines_reads_as_no_records_and_no_skips(self):
        result = stream_usage.read_log_lines([])
        assert result.records == ()
        assert result.skipped == 0


@pytest.mark.parametrize(("place", "value"), _WRONG_KIND_CASES, ids=repr)
def test_each_container_place_of_the_wrong_kind_is_one_skipped_line(place, value):
    answer = stream_usage.read_log_lines([_shaped_line({place: value})])

    assert answer.records == ()
    assert answer.skipped == 1


@pytest.mark.parametrize(("place", "value"), _ACCEPTED_CASES, ids=repr)
def test_the_named_kind_null_and_absence_are_not_the_wrong_shape(place, value):
    answer = stream_usage.read_log_lines([_shaped_line({place: value})])

    assert answer.skipped == 0
    assert len(answer.records) == _records_expected_with(place, value)


def test_the_readable_line_is_read_as_it_always_was():
    answer = stream_usage.read_log_lines([_shaped_line()])

    assert answer.skipped == 0
    (record,) = answer.records
    assert record.resource_attrs == {"service.name": "svc"}
    assert record.record_attrs == {"event.name": "api_request", "session.id": "s1", "cost_usd": 0.5}


def test_the_measured_line_alone_is_one_skipped_line():
    answer = stream_usage.read_log_lines([_MEASURED_LINE])

    assert answer.records == ()
    assert answer.skipped == 1


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(
            _line_of(
                _resource_of({"logRecords": [_USABLE_REQUEST]}),
                _resource_of({"logRecords": [_USABLE_SUBAGENT]}, resource=7),
            ),
            id="good-resource-then-bad-resource",
        ),
        pytest.param(
            _line_of(
                _resource_of({"logRecords": "x"}, resource=[]),
                _resource_of({"logRecords": [_USABLE_REQUEST]}),
            ),
            id="bad-resource-then-good-resource",
        ),
        pytest.param(
            _line_of(
                _resource_of({"logRecords": [_USABLE_REQUEST]}, {"logRecords": 0}),
            ),
            id="good-scope-then-bad-scope-container",
        ),
        pytest.param(
            _line_of(
                _resource_of({"logRecords": [_USABLE_REQUEST]}),
                {"scopeLogs": {}, "resource": {"attributes": []}},
            ),
            id="good-resource-then-bad-scope-list",
        ),
        pytest.param(
            _line_of(
                _resource_of(
                    {"logRecords": [_USABLE_REQUEST, {"attributes": "x"}, _USABLE_SUBAGENT]}
                ),
            ),
            id="good-records-around-a-bad-record",
        ),
        pytest.param(
            _line_of(
                _resource_of({"logRecords": [_USABLE_REQUEST]}, resource={"attributes": {}}),
            ),
            id="bad-resource-attributes-beside-readable-records",
        ),
        pytest.param(
            _line_of(
                _resource_of(
                    {"logRecords": [_USABLE_REQUEST, {"attributes": 5}]},
                    {"logRecords": True},
                    resource={"attributes": "x"},
                ),
                _resource_of({"logRecords": [_USABLE_SUBAGENT]}, resource=3),
            ),
            id="several-different-bad-places",
        ),
    ],
)
def test_a_wrong_shape_anywhere_in_a_line_gives_none_of_its_records(line):
    answer = stream_usage.read_log_lines([line])

    assert answer.records == ()
    assert answer.skipped == 1


@pytest.mark.parametrize(
    ("with_bad", "without_bad", "bad_count"),
    [
        pytest.param([_GOOD_A, _BAD_LINE, _GOOD_B], [_GOOD_A, _GOOD_B], 1, id="valid-bad-valid"),
        pytest.param([_BAD_LINE, _GOOD_A, _GOOD_B], [_GOOD_A, _GOOD_B], 1, id="bad-first"),
        pytest.param([_GOOD_A, _GOOD_B, _BAD_LINE], [_GOOD_A, _GOOD_B], 1, id="bad-last"),
        pytest.param(
            [_BAD_LINE, _GOOD_A, _BAD_OTHER, _GOOD_B, _BAD_LINE],
            [_GOOD_A, _GOOD_B],
            3,
            id="several-bad",
        ),
        pytest.param([_BAD_LINE, _BAD_OTHER], [], 2, id="only-bad"),
    ],
)
def test_a_wrong_shape_line_does_not_stop_the_read(with_bad, without_bad, bad_count):
    answer = stream_usage.read_log_lines(with_bad)
    reference = stream_usage.read_log_lines(without_bad)

    assert answer.records == reference.records
    assert answer.skipped == reference.skipped + bad_count


def test_a_wrong_shape_line_is_counted_beside_lines_skipped_for_other_reasons():
    answer = stream_usage.read_log_lines(["{not json", _BAD_LINE, "[1]", '{"body": {}}', _GOOD_A])

    assert len(answer.records) == 1
    assert answer.skipped == 4


def test_allowed_empty_containers_and_nulls_add_no_skip():
    lines = [
        _body_line({"resourceLogs": []}),
        _body_line({"resourceLogs": [{"resource": None, "scopeLogs": None}]}),
        _body_line({"resourceLogs": [{"resource": {}, "scopeLogs": []}]}),
        _body_line({"resourceLogs": [{"resource": {"attributes": None}, "scopeLogs": [{}]}]}),
        _body_line({"resourceLogs": [{"scopeLogs": [{"logRecords": []}]}]}),
        _body_line({"resourceLogs": [{"scopeLogs": [{"logRecords": None}]}]}),
        _body_line({"resourceLogs": None, "note": 1}),
        _GOOD_A,
    ]

    answer = stream_usage.read_log_lines(lines)

    assert answer.skipped == 0
    assert len(answer.records) == 1


def test_the_object_and_array_places_are_not_interchangeable():
    assert stream_usage.read_log_lines([_shaped_line({"resource": []})]).skipped == 1
    assert stream_usage.read_log_lines([_shaped_line({"resource": {}})]).skipped == 0
    assert stream_usage.read_log_lines([_shaped_line({"resource": None})]).skipped == 0
    assert stream_usage.read_log_lines([_shaped_line({"resource.attributes": {}})]).skipped == 1
    for readable in ([], None, _ABSENT):
        line = _shaped_line({"resource.attributes": readable})
        assert stream_usage.read_log_lines([line]).skipped == 0
    assert stream_usage.read_log_lines([_shaped_line({"scopeLogs": {}})]).skipped == 1
    assert stream_usage.read_log_lines([_shaped_line({"logRecords": {}})]).skipped == 1
    assert stream_usage.read_log_lines([_shaped_line({"record.attributes": {}})]).skipped == 1


@pytest.mark.parametrize(
    "entries",
    [[5], [None], ["text"], [[]], [5, None, "x"]],
)
def test_non_object_entries_are_counted_with_their_line_once(entries):
    for place in ("resourceLogs", "scopeLogs", "logRecords"):
        for line in (
            _shaped_line({place: [*entries, *_good_entry(place)]}),
            _shaped_line({place: [*_good_entry(place), *entries]}),
        ):
            answer = stream_usage.read_log_lines([line])
            assert answer.skipped == 1
            assert answer.records == ()


@pytest.mark.parametrize("place", ("resource.attributes", "record.attributes"))
@pytest.mark.parametrize("entry", _ODD_ATTRIBUTE_ENTRIES, ids=repr)
def test_an_attribute_entry_that_is_not_a_keyed_object_is_counted_with_its_line(place, entry):
    for entries in ([entry, _attr("kept", "yes")], [_attr("kept", "yes"), entry]):
        answer = stream_usage.read_log_lines([_shaped_line({place: entries})])

        assert answer.skipped == 1
        assert answer.records == ()


def test_attribute_values_that_cannot_be_decoded_keep_their_old_treatment():
    odd_values = [
        _attr("a", None),
        {"key": "b", "value": 7},
        {"key": "c"},
        {"key": "d", "value": []},
    ]
    answer = stream_usage.read_log_lines([_shaped_line({"record.attributes": odd_values})])
    assert answer.skipped == 0 and len(answer.records) == 1


@pytest.mark.parametrize("unhashable", [{}, []], ids=repr)
def test_an_unhashable_attribute_key_skips_the_line_beside_the_shape_check(unhashable):
    line = _shaped_line({"record.attributes": [{"key": unhashable, "value": {"stringValue": "v"}}]})

    answer = stream_usage.read_log_lines([line])

    assert answer.records == ()
    assert answer.skipped == 1


@pytest.mark.parametrize("place", _LOG_ATTRIBUTE_PLACES)
@pytest.mark.parametrize("bad_key", _BAD_KEYS, ids=repr)
def test_a_log_line_with_an_array_or_object_attribute_key_is_skipped_whole(place, bad_key):
    line = _shaped_line({place: [_bad_attr(bad_key)]})

    answer = stream_usage.read_log_lines([line])

    assert answer.records == ()
    assert answer.skipped == 1


@pytest.mark.parametrize("bad_key", _BAD_KEYS, ids=repr)
def test_a_valid_record_or_resource_on_a_rejected_log_line_is_not_reported(bad_key):
    good_record = _usable_record("good")
    bad_record = {"attributes": [_attr("session.id", "bad"), _bad_attr(bad_key)]}
    good_resource = {"attributes": [_attr("service.name", "ok")]}
    bad_resource = {"attributes": [_bad_attr(bad_key)]}
    in_one_scope = _body_line(
        {
            "resourceLogs": [
                {"scopeLogs": [{"logRecords": [good_record, bad_record, good_record]}]}
            ]
        }
    )
    across_resources = _body_line(
        {
            "resourceLogs": [
                {"resource": good_resource, "scopeLogs": [{"logRecords": [good_record]}]},
                {"resource": bad_resource, "scopeLogs": [{"logRecords": [good_record]}]},
                {"resource": good_resource, "scopeLogs": [{"logRecords": [good_record]}]},
            ]
        }
    )

    for line in (in_one_scope, across_resources):
        answer = stream_usage.read_log_lines([line])

        assert answer.records == ()
        assert answer.skipped == 1


def test_several_bad_keys_on_one_log_line_count_one_skipped_line():
    bad_record = {"attributes": [_bad_attr([]), _bad_attr({})]}
    line = _body_line(
        {
            "resourceLogs": [
                {
                    "resource": {"attributes": [_bad_attr(["k"]), _bad_attr({"a": 1})]},
                    "scopeLogs": [{"logRecords": [bad_record, bad_record]}],
                }
            ]
        }
    )

    answer = stream_usage.read_log_lines([line])

    assert answer.records == ()
    assert answer.skipped == 1


@pytest.mark.parametrize("place", _LOG_ATTRIBUTE_PLACES)
@pytest.mark.parametrize("key", [7, 1.5, True, False, "plain", ""], ids=repr)
def test_a_log_attribute_key_that_is_a_number_boolean_string_or_null_is_read_as_before(place, key):
    line = _shaped_line({place: [{"key": key, "value": {"stringValue": "x"}}]})

    answer = stream_usage.read_log_lines([line])

    assert answer.skipped == 0
    (record,) = answer.records
    attributes = record.resource_attrs if place == "resource.attributes" else record.record_attrs
    assert attributes == {key: "x"}


@pytest.mark.parametrize("place", _LOG_ATTRIBUTE_PLACES)
@pytest.mark.parametrize(
    "entry",
    [{"key": None, "value": {"stringValue": "x"}}, {"value": {"stringValue": "y"}}, 5],
    ids=repr,
)
def test_a_null_or_missing_log_attribute_key_counts_the_line(place, entry):
    line = _shaped_line({place: [entry, _attr("kept", "yes")]})

    answer = stream_usage.read_log_lines([line])

    assert answer.skipped == 1
    assert answer.records == ()


@pytest.mark.parametrize("bad_key", _BAD_KEYS, ids=repr)
def test_a_bad_attribute_key_beside_a_wrong_kind_container_counts_one_line(bad_key):
    line = _shaped_line(
        {"record.attributes": [_bad_attr(bad_key)], "resource.attributes": {"not": "a list"}}
    )

    answer = stream_usage.read_log_lines([line])

    assert answer.records == ()
    assert answer.skipped == 1


def test_a_bad_key_where_the_reader_does_not_look_is_walked_past():
    export = _shaped_export()
    scope = export["resourceLogs"][0]["scopeLogs"][0]
    scope["scope"] = {"name": "n", "attributes": [_bad_attr([])]}
    export["resourceLogs"][0]["resource"]["droppedAttributes"] = [_bad_attr({})]
    scope["logRecords"][0]["body"] = {"attributes": [_bad_attr(["k"])]}
    export["note"] = {"attributes": [_bad_attr([])]}

    answer = stream_usage.read_log_lines([_body_line(export)])

    assert answer.skipped == 0
    assert len(answer.records) == 1


def test_a_key_line_counts_with_the_unreadable_lines_around_it():
    lines = [_shaped_line(), "garbage {", _shaped_line({"record.attributes": [_bad_attr([])]})]

    answer = stream_usage.read_log_lines(lines)

    assert len(answer.records) == 1
    assert answer.skipped == 2


def test_a_wrong_kind_sibling_still_rejects_a_line_with_non_object_entries():
    export = _shaped_export()
    export["resourceLogs"] = [5, {"scopeLogs": [7, {"logRecords": "x"}]}]

    answer = stream_usage.read_log_lines([_body_line(export)])

    assert answer.records == ()
    assert answer.skipped == 1


@pytest.mark.parametrize(
    "body",
    [
        {"resourceLogs": [7]},
        {"resourceLogs": [None, "x"]},
        {"resourceLogs": [{"scopeLogs": [5, "x", None]}]},
        {"resourceLogs": [{"scopeLogs": [5, {"logRecords": [_usable_record()]}]}]},
        {"resourceLogs": [{"scopeLogs": [{"logRecords": [5, _usable_record()]}]}]},
    ],
)
def test_a_wrong_kind_container_inside_a_non_object_entry_is_counted_for_the_entry_only(body):
    answer = stream_usage.read_log_lines([_body_line(body)])

    assert answer.skipped == 1
    assert answer.records == ()


def test_each_log_container_with_a_non_object_entry_counts_the_line_once():
    for place in _CONTAINER_PLACES:
        good = _good_entry(place)
        for stray in _STRAY_ENTRIES:
            for entries in ([*good, stray, *good], [stray], [stray, stray, *good]):
                lines = [_GOOD_A, _shaped_line({place: entries}), _GOOD_B]
                answer = stream_usage.read_log_lines(lines)
                reference = stream_usage.read_log_lines([_GOOD_A, _GOOD_B])

                assert answer.skipped == 1
                assert answer.records == reference.records


def test_several_defects_on_one_log_line_count_it_once():
    export = _shaped_export()
    entry = export["resourceLogs"][0]
    entry["scopeLogs"].append(5)
    entry["scopeLogs"][0]["logRecords"].append(None)
    entry["scopeLogs"][0]["logRecords"][0]["attributes"].append({"value": {"stringValue": "v"}})
    entry["resource"]["attributes"].append(7)
    export["resourceLogs"].append(None)

    answer = stream_usage.read_log_lines([_body_line(export)])

    assert answer.skipped == 1
    assert answer.records == ()


def test_empty_missing_and_null_log_containers_and_a_body_without_resource_logs_are_not_counted():
    lines = [
        _body_line({"resourceLogs": []}),
        _body_line({"resourceLogs": None}),
        _body_line({"note": 1}),
        _body_line({"resourceLogs": [{"scopeLogs": []}]}),
        _body_line({"resourceLogs": [{"scopeLogs": None}]}),
        _body_line({"resourceLogs": [{}]}),
        _body_line({"resourceLogs": [{"scopeLogs": [{"logRecords": []}]}]}),
        _body_line({"resourceLogs": [{"scopeLogs": [{"logRecords": None}]}]}),
        _body_line({"resourceLogs": [{"scopeLogs": [{}]}]}),
        _body_line({"resourceLogs": [{"scopeLogs": [{"logRecords": [{}]}]}]}),
        _body_line(
            {"resourceLogs": [{"scopeLogs": [{"logRecords": [{"attributes": []}]}]}]}
        ),
    ]

    answer = stream_usage.read_log_lines(lines)

    assert answer.skipped == 0


@pytest.mark.parametrize("place", ("resource.attributes", "record.attributes"))
@pytest.mark.parametrize(
    "entry",
    [5, {"value": {"stringValue": "v"}}, {"key": None, "value": {"stringValue": "v"}}],
    ids=repr,
)
def test_record_and_resource_attributes_with_a_non_object_or_keyless_entry_count_the_line(
    place, entry
):
    for entries in (
        [_attr("before", "1"), entry, _attr("after", "2")],
        [entry, entry],
    ):
        answer = stream_usage.read_log_lines([_GOOD_A, _shaped_line({place: entries})])

        assert answer.skipped == 1
        assert len(answer.records) == 1


@pytest.mark.parametrize("place", ("resource.attributes", "record.attributes"))
@pytest.mark.parametrize("key", [7, 1.5, True, False, "plain", ""], ids=repr)
def test_numeric_boolean_and_string_attribute_keys_and_undecodable_values_read_as_before(
    place, key
):
    entries = [{"key": key, "value": {"stringValue": "x"}}, {"key": "u", "value": 7}]
    answer = stream_usage.read_log_lines([_shaped_line({place: entries})])

    assert answer.skipped == 0
    assert len(answer.records) == 1


def test_structured_attribute_keys_are_still_rejected_beside_the_new_forms():
    for key in ([], {}):
        line = _shaped_line({"record.attributes": [_attr("a", "b"), _bad_attr(key)]})
        assert stream_usage.read_log_lines([line]).skipped == 1


def test_a_good_record_beside_a_stray_entry_goes_with_its_line():
    stray = _body_line(
        {
            "resourceLogs": [
                {
                    "scopeLogs": [
                        {"logRecords": [5, _usable_record("S"), _usable_record("S")]}
                    ]
                }
            ]
        }
    )

    answer = stream_usage.read_log_lines([stray])
    rows = stream_usage.agent_rows(answer.records)

    assert answer.skipped == 1
    assert answer.records == ()
    assert rows == ()
