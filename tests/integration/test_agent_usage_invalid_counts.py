"""Verify agent usage invalid counts."""

from __future__ import annotations

from test_agent_usage import (
    NOT_A_NUMBER_VALUES,
    SUMMED_FIELDS,
    _api_request,
    _raw_logs_line,
    _record,
    _request_attributes,
    _write_stream,
    directory_named_logs,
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


class TestInvalidValueCounts:
    @pytest.mark.parametrize("field", SUMMED_FIELDS)
    @pytest.mark.parametrize("bad", NOT_A_NUMBER_VALUES)
    def test_invalid_value_adds_nothing_and_is_counted_once_per_field(self, field, bad):
        valid = _api_request(**{field: 7})
        invalid = _api_request(**{field: bad})

        (row,) = stream_usage.agent_rows((valid, invalid))

        assert getattr(row, field) == 7
        assert row.request_count == 2
        assert row.invalid_values == {field: 1}

    @pytest.mark.parametrize(
        "envelope",
        [
            pytest.param(None, id="present-null"),
            pytest.param({"boolValue": True}, id="true"),
            pytest.param({"boolValue": False}, id="false"),
            pytest.param({"stringValue": ""}, id="empty-string"),
            pytest.param({"stringValue": "abc"}, id="non-numeric-string"),
            pytest.param({"intValue": "abc"}, id="int-value-holding-no-number"),
            pytest.param({"unknownValue": 3}, id="object-with-none-of-the-four-keys"),
            pytest.param([1, 2], id="list"),
            pytest.param({"nested": {"a": 1}}, id="object"),
        ],
    )
    @pytest.mark.parametrize("field", SUMMED_FIELDS)
    def test_every_unreadable_shape_is_one_count_through_the_real_decoder(self, field, envelope):
        line = _raw_logs_line(
            [
                _request_attributes(**{field: envelope}),
                _request_attributes(**{field: {"intValue": 4}}),
            ]
        )

        read = stream_usage.read_log_lines([line])
        (row,) = stream_usage.agent_rows(read.records)

        assert read.skipped == 0
        assert row.request_count == 2
        assert getattr(row, field) == 4
        assert row.invalid_values == {field: 1}

    @pytest.mark.parametrize("field", SUMMED_FIELDS)
    def test_absent_field_adds_no_count(self, field):
        with_field = _api_request(**{field: 5})
        without = _api_request()
        del without.record_attrs[field]

        (row,) = stream_usage.agent_rows((with_field, without))

        assert getattr(row, field) == 5
        assert row.invalid_values == {}

    @pytest.mark.parametrize("field", SUMMED_FIELDS)
    def test_value_only_in_resource_attributes_is_absent(self, field):
        attrs = {"event.name": "api_request", "session.id": "sid-1"}
        record = _record(attrs, resource_attrs={field: "abc"})

        (row,) = stream_usage.agent_rows((record,))

        assert getattr(row, field) == 0
        assert row.invalid_values == {}

    def test_present_invalid_record_value_counts_even_when_resource_has_a_valid_one(self):
        record = _record(
            {"event.name": "api_request", "session.id": "sid-1", "cost_usd": "abc"},
            resource_attrs={"cost_usd": 9.0},
        )

        (row,) = stream_usage.agent_rows((record,))

        assert row.cost_usd == 0
        assert row.invalid_values == {"cost_usd": 1}

    @pytest.mark.parametrize(
        "number, expected",
        [
            (3, 3),
            (2.5, 2.5),
            (0, 0),
            (0.0, 0),
            ("0", 0),
            ("7", 7),
            ({"intValue": "3"}, None),
            ("2.5", 2.5),
            ("1e3", 1000.0),
            ("+5", 5),
            ("-5", -5),
            (" 5 ", 5),
        ],
    )
    def test_numbers_keep_their_results_and_are_never_counted(self, number, expected):
        if isinstance(number, dict):
            line = _raw_logs_line([_request_attributes(duration_ms=number)])
            (row,) = stream_usage.agent_rows(stream_usage.read_log_lines([line]).records)
            assert row.duration_ms == 3
        else:
            (row,) = stream_usage.agent_rows((_api_request(duration_ms=number),))
            assert row.duration_ms == expected
        assert row.invalid_values == {}

    @pytest.mark.parametrize(
        "text, reads_as", [("nan", math.isnan), ("inf", lambda n: n == math.inf)]
    )
    def test_nan_and_inf_keep_the_acceptance_as_number_gives_them(self, text, reads_as):
        # Today (6de1734) these strings read as the non-finite floats Python parses them to; the
        # change moves no value across the line (CP-624), so they still do, and are not counted.
        (row,) = stream_usage.agent_rows((_api_request(cost_usd=text),))

        assert reads_as(row.cost_usd)
        assert reads_as(stream_usage.as_number(text))
        assert row.invalid_values == {}

    @pytest.mark.parametrize("zero", [0, 0.0, "0", "0.0"])
    def test_valid_zero_is_not_an_invalid_value(self, zero):
        (row,) = stream_usage.agent_rows((_api_request(**{f: zero for f in SUMMED_FIELDS}),))

        assert [getattr(row, f) for f in SUMMED_FIELDS] == [0] * 6
        assert row.invalid_values == {}

    def test_counts_are_per_row_and_do_not_leak_between_rows(self):
        dirty = _api_request(**{"session.id": "sid-dirty", "cost_usd": "abc"})
        clean = _api_request(**{"session.id": "sid-clean"})

        rows = {r.session_id: r for r in stream_usage.agent_rows((dirty, clean))}

        assert rows["sid-dirty"].invalid_values == {"cost_usd": 1}
        assert rows["sid-clean"].invalid_values == {}

    def test_count_does_not_split_or_reorder_rows(self):
        records = (
            _api_request(**{"session.id": "first", "cost_usd": 0.5}),
            _api_request(**{"session.id": "second", "cost_usd": "abc"}),
            _api_request(**{"session.id": "first", "cost_usd": "abc"}),
            _api_request(**{"session.id": "third", "cost_usd": 0.1}),
        )

        rows = stream_usage.agent_rows(records)

        assert [r.session_id for r in rows] == ["first", "second", "third"]
        assert [r.request_count for r in rows] == [2, 1, 1]

    def test_invalid_value_in_filtered_out_record_is_counted_nowhere(self):
        kept = _api_request(**{"session.id": "keep", "cost_usd": 1.0})
        dropped = _api_request(**{"session.id": "drop", "cost_usd": "abc"})

        rows = stream_usage.agent_rows((kept, dropped), where=(("session.id", "keep"),))
        nothing = stream_usage.agent_rows((kept, dropped), where=(("session.id", "none"),))

        assert [r.invalid_values for r in rows] == [{}]
        assert nothing == ()

    def test_chosen_label_prefix_splits_groups_before_counting(self):
        records = (
            _api_request(**{"team.arm": "a", "cost_usd": "abc"}),
            _api_request(**{"team.arm": "b", "cost_usd": 1.0}),
            _api_request(**{"team.arm": "b", "duration_ms": "abc"}),
        )

        rows = {r.labels["team.arm"]: r for r in stream_usage.agent_rows(records, prefix="team")}

        assert rows["a"].invalid_values == {"cost_usd": 1}
        assert rows["b"].invalid_values == {"duration_ms": 1}

    def test_non_api_request_events_carrying_the_six_names_are_not_counted(self):
        other = _record(
            {"event.name": "subagent_completed", **{f: "abc" for f in SUMMED_FIELDS}}
        )

        assert stream_usage.agent_rows((other, _api_request())) [0].invalid_values == {}

    def test_all_values_invalid_gives_zero_figures_and_six_counts(self):
        records = (
            _api_request(**{f: "abc" for f in SUMMED_FIELDS}),
            _api_request(**{f: True for f in SUMMED_FIELDS}),
        )

        (row,) = stream_usage.agent_rows(records)

        assert [getattr(row, f) for f in SUMMED_FIELDS] == [0] * 6
        assert row.request_count == 2
        assert row.invalid_values == {f: 2 for f in SUMMED_FIELDS}

    def test_all_fields_absent_gives_zero_figures_and_no_count(self):
        record = _record({"event.name": "api_request", "session.id": "sid-1"})

        (row,) = stream_usage.agent_rows((record,))

        assert [getattr(row, f) for f in SUMMED_FIELDS] == [0] * 6
        assert row.request_count == 1
        assert row.invalid_values == {}

    def test_agent_row_default_count_map_is_empty_and_independent(self):
        positional = stream_usage.AgentRow("s", None, None, None, {}, (), 1, 1, 2, 3, 4, 0.5, 6)
        keyword = stream_usage.AgentRow(
            session_id="s",
            workflow_run_id=None,
            query_source=None,
            agent_name=None,
            labels={},
            models=(),
            request_count=1,
            input_tokens=1,
            output_tokens=2,
            cache_read_tokens=3,
            cache_creation_tokens=4,
            cost_usd=0.5,
            duration_ms=6,
        )

        assert positional.invalid_values == {} == keyword.invalid_values
        assert positional.invalid_values is not keyword.invalid_values

    def test_read_report_rows_carry_the_same_counts_the_renderers_print(self, tmp_path):
        _write_stream(
            tmp_path,
            [_raw_logs_line([_request_attributes(output_tokens={"stringValue": "abc"})])],
        )

        report = stream_usage.read_report(stream_usage.build_reader(tmp_path))

        assert [r.invalid_values for r in report.rows] == [{"output_tokens": 1}]

    def test_as_number_still_reads_a_non_number_as_zero(self):
        assert stream_usage.as_number("abc") == 0
        assert stream_usage.as_number(True) == 0
        assert stream_usage.as_number(None) == 0
