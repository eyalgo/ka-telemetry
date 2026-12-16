"""Verify agent usage subagent counts."""

from __future__ import annotations

from test_agent_usage import (
    COMPLETED_FIELDS,
    COUNT_PROPERTIES,
    _api_request,
    _attr_request_only,
    _completed_attributes,
    _raw_logs_line,
    _record,
    _row_counts,
    _rows_read,
    _subagent_completed,
    _write_stream,
    dataclasses,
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


class TestSubagentRowCounts:
    @pytest.mark.parametrize("field", COMPLETED_FIELDS)
    def test_a_non_parsing_string_beside_a_valid_value_is_counted_for_that_field_only(self, field):
        other = next(name for name in COMPLETED_FIELDS if name != field)
        (row,) = _rows_read(
            _completed_attributes(**{field: {"intValue": 40}, other: {"intValue": 2}}),
            _completed_attributes(**{field: {"stringValue": "slow"}, other: {"intValue": 3}}),
        )

        assert getattr(row, field) == 40
        assert getattr(row, COUNT_PROPERTIES[field]) == 1
        assert getattr(row, COUNT_PROPERTIES[other]) == 0
        assert row.count == 2

    @pytest.mark.parametrize("field", COMPLETED_FIELDS)
    @pytest.mark.parametrize("bad", [True, False], ids=["true", "false"])
    def test_a_bool_value_is_counted_for_each_field_separately(self, field, bad):
        (row,) = _rows_read(
            _completed_attributes(**{field: {"intValue": 9}}),
            _completed_attributes(**{field: {"boolValue": bad}}),
        )

        assert getattr(row, field) == 9
        assert getattr(row, COUNT_PROPERTIES[field]) == 1

    @pytest.mark.parametrize(
        "envelope",
        [
            pytest.param({"stringValue": ""}, id="empty-string"),
            pytest.param(None, id="explicit-null"),
            pytest.param({"intValue": "abc"}, id="int-value-holding-no-number"),
            pytest.param({"unknownValue": 3}, id="object-with-none-of-the-four-keys"),
            pytest.param([1, 2], id="list"),
            pytest.param({"nested": {"a": 1}}, id="object"),
        ],
    )
    @pytest.mark.parametrize("field", COMPLETED_FIELDS)
    def test_each_non_number_shape_is_counted(self, field, envelope):
        (row,) = _rows_read(
            _completed_attributes(**{field: {"intValue": 4}}),
            _completed_attributes(**{field: envelope}),
        )

        assert getattr(row, field) == 4
        assert getattr(row, COUNT_PROPERTIES[field]) == 1

    @pytest.mark.parametrize("field", COMPLETED_FIELDS)
    def test_valid_numbers_and_numeric_strings_add_to_the_figure_with_no_count(self, field):
        values = [0, -3, 2.5, "43", "2.5", "1e3", "7"]
        records = [_subagent_completed(**{field: value}) for value in values]

        (row,) = stream_usage.subagent_rows(tuple(records))

        assert getattr(row, field) == pytest.approx(0 - 3 + 2.5 + 43 + 2.5 + 1000 + 7)
        assert getattr(row, COUNT_PROPERTIES[field]) == 0

    @pytest.mark.parametrize("field", COMPLETED_FIELDS)
    def test_nan_and_inf_strings_are_read_as_today_with_no_finite_number_rule(self, field):
        record_nan = _subagent_completed(**{field: "nan"})
        record_inf = _subagent_completed(**{field: "inf"})

        (row,) = stream_usage.subagent_rows((record_nan, record_inf))

        assert getattr(row, COUNT_PROPERTIES[field]) == 0
        read_as_today = stream_usage.as_number("nan") + stream_usage.as_number("inf")
        assert str(getattr(row, field)) == str(read_as_today)

    def test_an_invalid_record_still_counts_toward_the_row_count(self):
        (row,) = stream_usage.subagent_rows(
            (_subagent_completed(), _subagent_completed(duration_ms="slow"))
        )

        assert row.count == 2
        assert _row_counts(row) == (1, 0)

    def test_absent_field_adds_nothing_and_counts_nothing(self):
        no_duration = _subagent_completed(total_tool_uses=2)
        del no_duration.record_attrs["duration_ms"]
        no_tools = _subagent_completed(duration_ms=40)
        del no_tools.record_attrs["total_tool_uses"]

        (row,) = stream_usage.subagent_rows(
            (_subagent_completed(duration_ms=100, total_tool_uses=3), no_duration, no_tools)
        )

        assert (row.duration_ms, row.total_tool_uses) == (140, 5)
        assert _row_counts(row) == (0, 0)

    @pytest.mark.parametrize("field", COMPLETED_FIELDS)
    def test_a_field_carried_only_by_resource_attributes_is_absent(self, field):
        record = _record(
            {"event.name": "subagent_completed", "session.id": "s1", "agent_type": "Explore"},
            resource_attrs={field: "abc"},
        )

        (row,) = stream_usage.subagent_rows((record,))

        assert getattr(row, field) == 0
        assert _row_counts(row) == (0, 0)

    def test_all_invalid_or_absent_group_shows_zero_figures(self):
        absent = _subagent_completed(total_tool_uses=True)
        del absent.record_attrs["duration_ms"]

        (row,) = stream_usage.subagent_rows(
            (_subagent_completed(duration_ms="x", total_tool_uses=None), absent)
        )

        assert (row.duration_ms, row.total_tool_uses) == (0, 0)
        assert _row_counts(row) == (1, 2)

    def test_counts_are_kept_per_session_and_agent_type_in_todays_order(self):
        records = (
            _subagent_completed(duration_ms="x", agent_type="b"),
            _subagent_completed(**{"session.id": "s0"}, total_tool_uses="y", agent_type="a"),
            _subagent_completed(agent_type="b"),
            _record({"event.name": "subagent_completed", "duration_ms": "z"}),
        )

        rows = stream_usage.subagent_rows(records)

        assert [(r.session_id, r.agent_type, _row_counts(r)) for r in rows] == [
            (None, None, (1, 0)),
            ("s0", "a", (0, 1)),
            ("sid-1", "b", (1, 0)),
        ]

    def test_other_record_kinds_and_total_tokens_add_no_count(self):
        request = _api_request(duration_ms="slow")
        tokens = _subagent_completed(total_tokens="many")

        (row,) = stream_usage.subagent_rows((request, tokens))

        assert row.count == 1
        assert _row_counts(row) == (0, 0)

    @pytest.mark.parametrize(
        "where",
        [
            pytest.param((("session.id", "s1"),), id="session-filter"),
            # A request-only attribute: the completed records carry none, so a count taken over
            # the records the filter matches would differ from the row's whole-group count.
            pytest.param((("query_source", "main"),), id="request-only-filter"),
        ],
    )
    def test_row_counts_do_not_depend_on_a_where_selection(self, tmp_path, where):
        line = _raw_logs_line(
            [
                _completed_attributes(duration_ms={"stringValue": "slow"}),
                _completed_attributes(total_tool_uses={"boolValue": True}),
                _attr_request_only("s1", query_source="main"),
                _attr_request_only("s1", query_source="other"),
                _attr_request_only("s2", query_source="other"),
            ]
        )
        reader_dir = _write_stream(tmp_path, [line])
        whole = stream_usage.subagent_rows(stream_usage.read_log_lines([line]).records)

        narrowed = stream_usage.read_report(
            stream_usage.build_reader(reader_dir), where=where
        ).subagent_rows

        assert [_row_counts(r) for r in narrowed] == [_row_counts(r) for r in whole] == [(1, 1)]
        assert [r.count for r in narrowed] == [2]

    def test_five_argument_subagent_row_still_builds_with_zero_counts(self):
        row = stream_usage.SubagentRow("s", "Explore", 1, 0, 0)

        assert _row_counts(row) == (0, 0)

    def test_subagent_row_counts_stay_out_of_asdict_and_replace(self):
        clean = stream_usage.SubagentRow("s", "Explore", 1, 5, 2)
        counted = stream_usage.SubagentRow(
            "s", "Explore", 3, 5, 2, duration_ms_invalid=2, total_tool_uses_invalid=1
        )
        keys = ["session_id", "agent_type", "count", "duration_ms", "total_tool_uses"]

        assert list(dataclasses.asdict(clean)) == keys
        assert list(dataclasses.asdict(counted)) == keys
        assert dataclasses.asdict(counted) == dataclasses.asdict(clean) | {"count": 3}
        assert _row_counts(counted) == (2, 1)
        for name in COUNT_PROPERTIES.values():
            with pytest.raises(AttributeError):
                setattr(counted, name, 9)
