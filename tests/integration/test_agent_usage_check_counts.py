"""Verify agent usage check counts."""

from __future__ import annotations

from test_agent_usage import (
    _MISMATCH_CAUSES,
    _NO_METRIC_CAUSES,
    _UNSET,
    _VALID_COST,
    _api_request,
    _attr,
    _cost_metric,
    _counted_report,
    _counts,
    _enveloped_attribute,
    _metrics_line,
    _raw_logs_export_line,
    _raw_point,
    _raw_request,
    _write_stream,
    dataclasses,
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


class TestSessionCheckCounts:
    """CP-645: the two counts are read-only properties of the session check; the dataclass keeps
    its five fields, their order and its `asdict`."""

    def test_four_argument_session_check_reads_both_counts_as_zero(self):
        check = stream_usage.SessionMetricsCheck("s", 0.5, None, None)

        assert (check.invalid_log_cost_count, check.invalid_metric_cost_count) == (0, 0)

    def test_session_check_asdict_and_field_order_unchanged_in_all_three_verdict_states(self):
        checks = (
            stream_usage.SessionMetricsCheck("s", 0.5, None, None),
            stream_usage.SessionMetricsCheck("s", 1.0, 2.0, False),
            stream_usage.SessionMetricsCheck("s", 1.0, 1.0, True),
        )
        fields = ["session_id", "log_cost_usd", "metric_cost_usd", "within_tolerance"]

        for check, causes in zip(
            checks, (tuple(_NO_METRIC_CAUSES), tuple(_MISMATCH_CAUSES), ()), strict=True
        ):
            assert [f.name for f in dataclasses.fields(check)] == fields + ["possible_causes"]
            assert dataclasses.asdict(check) == {
                "session_id": check.session_id,
                "log_cost_usd": check.log_cost_usd,
                "metric_cost_usd": check.metric_cost_usd,
                "within_tolerance": check.within_tolerance,
                "possible_causes": causes,
            }
            assert (check.invalid_log_cost_count, check.invalid_metric_cost_count) == (0, 0)

    @pytest.mark.parametrize("name", ["invalid_log_cost_count", "invalid_metric_cost_count"])
    def test_count_properties_cannot_be_assigned(self, name):
        check = stream_usage.SessionMetricsCheck("s", 0.5, None, None)

        assert getattr(check, name) == 0
        with pytest.raises(AttributeError):
            setattr(check, name, 3)
        assert getattr(check, name) == 0

    def test_direct_metrics_check_returns_zero_counts_even_when_rows_carry_invalid_costs(self):
        rows = stream_usage.agent_rows(
            (
                _api_request(**{"session.id": "s"}, cost_usd="abc"),
                _api_request(**{"session.id": "s"}),
            )
        )
        (row,) = rows
        assert row.invalid_values == {"cost_usd": 1}
        points = stream_usage.read_metric_lines(
            [_metrics_line(_cost_metric([_raw_point("s", asDouble="abc")]))]
        )

        (check,) = stream_usage.metrics_check(rows, points)

        assert (check.invalid_log_cost_count, check.invalid_metric_cost_count) == (0, 0)
        assert check.log_cost_usd == pytest.approx(0.1)
        assert check.metric_cost_usd == 0.0


class TestReportCountsInvalidValues:
    """CP-639–CP-642 through `read_report`, over real files."""

    def test_report_checks_count_invalid_request_costs_and_metric_points_per_session(
        self, tmp_path
    ):
        records = [
            _raw_request("s1", _VALID_COST),
            _raw_request("s1", {"stringValue": "abc"}),
            _raw_request("s1", {"boolValue": True}),
            _raw_request("s1", _UNSET),
            _raw_request("s1", {"stringValue": "0.1"}),
            _raw_request("s2", {"doubleValue": 0.2}),
        ]
        points = [
            _raw_point("s1", asDouble=0.3),
            _raw_point("s1", asDouble="abc"),
            _raw_point("s1", asDouble=True),
            _raw_point("s1"),
            _raw_point("s1", asDouble=None),
            _raw_point("s1", asInt="0.2"),
            _raw_point("s2", asDouble="xyz"),
        ]

        report = _counted_report(tmp_path, records, points)

        s1, s2 = report.metrics_check
        assert (s1.session_id, s1.invalid_log_cost_count, s1.invalid_metric_cost_count) == (
            "s1", 2, 2,
        )
        assert s1.log_cost_usd == pytest.approx(0.5)
        assert s1.metric_cost_usd == pytest.approx(0.5)
        assert (s2.session_id, s2.invalid_log_cost_count, s2.invalid_metric_cost_count) == (
            "s2", 0, 1,
        )
        assert s2.log_cost_usd == pytest.approx(0.2)
        assert s2.metric_cost_usd == 0.0
        assert s2.within_tolerance is False

    @pytest.mark.parametrize(
        "members, counted, value",
        [
            ({}, 0, 0.0),
            ({"asDouble": None}, 0, 0.0),
            ({"asInt": None}, 0, 0.0),
            ({"asDouble": None, "asInt": None}, 0, 0.0),
            ({"asDouble": None, "asInt": 5}, 0, 5.0),
            ({"asDouble": None, "asInt": "7"}, 0, 7.0),
            ({"asDouble": None, "asInt": "abc"}, 1, 0.0),
            ({"asInt": "abc"}, 1, 0.0),
            ({"asDouble": 0.25, "asInt": "abc"}, 0, 0.25),
            ({"asDouble": "abc", "asInt": 5}, 1, 0.0),
            ({"asDouble": "0.5", "asInt": 5}, 0, 0.5),
            ({"asDouble": False}, 1, 0.0),
            ({"asDouble": True, "asInt": 5}, 1, 0.0),
            ({"asDouble": 0}, 0, 0.0),
            ({"asDouble": ""}, 1, 0.0),
            ({"asDouble": [1]}, 1, 0.0),
            ({"asDouble": {"x": 1}}, 1, 0.0),
            ({"asInt": True}, 1, 0.0),
            ({"asInt": False}, 1, 0.0),
            ({"asInt": 0}, 0, 0.0),
            ({"asInt": ""}, 1, 0.0),
            ({"asInt": [2]}, 1, 0.0),
            ({"asInt": {"x": 2}}, 1, 0.0),
        ],
    )
    def test_report_metric_selection_cases(self, tmp_path, members, counted, value):
        point = _raw_point("s1", **members)

        report = _counted_report(tmp_path, [_raw_request("s1", _VALID_COST)], [point])

        assert _counts(report) == {"s1": (0, counted)}
        (check,) = report.metrics_check
        assert check.metric_cost_usd == pytest.approx(value)
        (legacy,) = stream_usage.read_metric_lines(
            [_metrics_line(_cost_metric([point]))]
        )
        assert legacy.value == pytest.approx(value)

    def test_valid_numbers_are_added_and_not_counted(self, tmp_path):
        numbers = [
            _raw_point("s1", asDouble=1.5),
            _raw_point("s1", asDouble=0),
            _raw_point("s1", asDouble=-2),
            _raw_point("s1", asDouble="0.1"),
            _raw_point("s1", asDouble="43"),
            _raw_point("s1", asDouble="1e3"),
            _raw_point("s1", asInt="0.2"),
        ]
        costs = [
            {"doubleValue": 1.5},
            {"doubleValue": 0},
            {"doubleValue": -2},
            {"stringValue": "0.1"},
            {"stringValue": "43"},
            {"stringValue": "1e3"},
            {"intValue": "7"},
        ]
        records = [_raw_request("s1", cost) for cost in costs]

        report = _counted_report(tmp_path, records, numbers)

        (check,) = report.metrics_check
        assert _counts(report) == {"s1": (0, 0)}
        assert check.metric_cost_usd == pytest.approx(1042.8)
        assert check.log_cost_usd == pytest.approx(1049.6)

    def test_nan_and_inf_strings_are_numbers_to_today_s_rule_and_are_not_counted(self, tmp_path):
        records = [
            _raw_request("s-nan", {"stringValue": "nan"}),
            _raw_request("s-inf", {"stringValue": "inf"}),
        ]
        points = [_raw_point("s-nan", asDouble="nan"), _raw_point("s-inf", asDouble="inf")]

        report = _counted_report(tmp_path, records, points)

        assert _counts(report) == {"s-inf": (0, 0), "s-nan": (0, 0)}
        by_session = {check.session_id: check for check in report.metrics_check}
        assert math.isnan(by_session["s-nan"].metric_cost_usd)
        assert math.isinf(by_session["s-inf"].metric_cost_usd)

    @pytest.mark.parametrize(
        "cost",
        [
            {"intValue": "oops"},
            _UNSET,
            None,
            {},
            {"unsupported": 1},
            {"doubleValue": [1.0]},
            {"stringValue": {"x": 1}},
            {"stringValue": ""},
            {"stringValue": "abc"},
            {"boolValue": True},
            {"boolValue": False},
        ],
        ids=[
            "malformed-int", "no-value-member", "null-value", "empty-envelope", "unsupported",
            "list", "object", "empty-string", "string", "true", "false",
        ],
    )
    def test_request_cost_forms_counted_as_invalid(self, tmp_path, cost):
        record = {
            "attributes": [
                _attr("event.name", "api_request"),
                _attr("session.id", "s1"),
                _enveloped_attribute("cost_usd", cost),
            ]
        }
        records = [_raw_request("s1", _VALID_COST), record]

        report = _counted_report(tmp_path, records, [_raw_point("s1", asDouble=0.4)])

        assert _counts(report) == {"s1": (1, 0)}
        (check,) = report.metrics_check
        assert check.log_cost_usd == pytest.approx(0.4)

    def test_request_cost_in_resource_attributes_only_is_absent_and_other_events_are_ignored(
        self, tmp_path
    ):
        records = [
            _raw_request("s1", _VALID_COST),
            _raw_request("s1", _UNSET),
            _raw_request("s1", {"stringValue": "abc"}, event="user_prompt"),
        ]
        _write_stream(
            tmp_path,
            [
                _raw_logs_export_line(
                    records, [_enveloped_attribute("cost_usd", {"stringValue": "abc"})]
                )
            ],
            [_metrics_line(_cost_metric([_raw_point("s1", asDouble=0.4)]))],
        )

        report = stream_usage.read_report(stream_usage.build_reader(tmp_path))

        assert _counts(report) == {"s1": (0, 0)}
        assert report.metrics_check[0].log_cost_usd == pytest.approx(0.4)

    def test_counts_accumulate_across_exports_and_never_bleed_between_sessions(self, tmp_path):
        records = [
            _raw_request("s1", {"stringValue": "abc"}),
            _raw_request("s2", _VALID_COST),
            _raw_request("s2", {"boolValue": True}),
            _raw_request("s3", _VALID_COST),
        ]
        exports = [
            [_raw_point("s1", asDouble="abc"), _raw_point("s2", asDouble=0.4)],
            [_raw_point("s1", asDouble=False), _raw_point("s1", asDouble=0.1)],
            [
                _raw_point(None, asDouble="abc"),
                _raw_point("ghost", asDouble="abc"),
                _raw_point("s2", asDouble="abc"),
            ],
        ]

        report = _counted_report(tmp_path, records, exports)

        assert _counts(report) == {"s1": (1, 2), "s2": (1, 1), "s3": (0, 0)}
        assert report.metrics_check[2].metric_cost_usd is None

    def test_where_and_prefix_do_not_narrow_counts_within_a_shown_session(self, tmp_path):
        records = [
            _raw_request("s1", _VALID_COST, query_source="sdk", agent="a"),
            _raw_request("s1", {"stringValue": "abc"}, query_source="other", agent="b"),
            _raw_request("s1", {"boolValue": False}, query_source="other", agent="c"),
            _raw_request("s1", {"boolValue": True}, query_source="other", agent="c"),
            _raw_request("s2", {"stringValue": "abc"}, query_source="other"),
        ]
        points = [_raw_point("s1", asDouble=0.4)]

        narrowed = _counted_report(
            tmp_path, records, points, where=(("query_source", "sdk"),), prefix="team"
        )

        assert [row.session_id for row in narrowed.rows] == ["s1"]
        assert narrowed.rows[0].invalid_values == {}
        assert _counts(narrowed) == {"s1": (3, 0)}

    def test_session_with_only_invalid_or_valueless_points_keeps_a_metric_figure(self, tmp_path):
        records = [_raw_request("invalid", _VALID_COST), _raw_request("valueless", _VALID_COST)]
        records.append(_raw_request("none", _VALID_COST))
        points = [
            _raw_point("invalid", asDouble="x"),
            _raw_point("invalid", asDouble=True),
            _raw_point("valueless"),
            _raw_point("valueless", asDouble=None),
        ]

        report = _counted_report(tmp_path, records, points)

        by_session = {check.session_id: check for check in report.metrics_check}
        assert by_session["invalid"].metric_cost_usd == 0.0
        assert by_session["valueless"].metric_cost_usd == 0.0
        assert by_session["none"].metric_cost_usd is None
        assert by_session["invalid"].within_tolerance is False
        assert _counts(report) == {"invalid": (0, 2), "none": (0, 0), "valueless": (0, 0)}

    def test_filtered_out_sessions_and_streams_without_requests_give_no_count_entries(
        self, tmp_path
    ):
        records = [
            _raw_request("s1", {"stringValue": "abc"}, query_source="sdk"),
            _raw_request("s2", {"stringValue": "abc"}, query_source="other"),
        ]
        points = [_raw_point("s1", asDouble="x"), _raw_point("s2", asDouble="x")]

        report = _counted_report(
            tmp_path, records, points, where=(("query_source", "sdk"),)
        )

        assert _counts(report) == {"s1": (1, 1)}

        quiet = tmp_path / "quiet"
        quiet.mkdir()
        empty = _counted_report(
            quiet, [_raw_request("s1", {"stringValue": "abc"}, event="user_prompt")], points
        )
        assert empty.metrics_check == ()

    def test_missing_metrics_file_still_carries_request_cost_counts(self, tmp_path):
        records = [_raw_request("s1", _VALID_COST), _raw_request("s1", {"stringValue": "abc"})]

        report = _counted_report(tmp_path, records, None)

        assert report.metrics_state is stream_usage.ReadState.NOTHING_RECEIVED
        assert _counts(report) == {"s1": (1, 0)}
        assert report.metrics_check[0].metric_cost_usd is None

    def test_unreadable_lines_are_not_counted_as_invalid_values(self, tmp_path):
        records = [_raw_request("s1", _VALID_COST), _raw_request("s1", {"stringValue": "abc"})]
        _write_stream(
            tmp_path,
            ["not json {", _raw_logs_export_line(records), '"a string"'],
            [
                "also not json",
                _metrics_line(_cost_metric([_raw_point("s1", asDouble="abc")])),
                '{"body": {}}',
            ],
        )

        report = stream_usage.read_report(stream_usage.build_reader(tmp_path))

        assert (report.skipped_lines, report.skipped_metric_lines) == (2, 2)
        assert _counts(report) == {"s1": (1, 1)}

    def test_diagnostics_are_independent_between_reads(self, tmp_path):
        first, second = tmp_path / "first", tmp_path / "second"
        first.mkdir()
        second.mkdir()
        invalid = _counted_report(
            first,
            [_raw_request("s1", {"stringValue": "abc"})],
            [_raw_point("s1", asDouble="abc")],
        )
        clean = _counted_report(
            second, [_raw_request("s1", _VALID_COST)], [_raw_point("s1", asDouble=0.4)]
        )
        again = stream_usage.read_report(stream_usage.build_reader(first))

        assert _counts(invalid) == {"s1": (1, 1)}
        assert _counts(clean) == {"s1": (0, 0)}
        assert _counts(again) == {"s1": (1, 1)}

    def test_unopenable_metrics_make_no_checks_and_no_count_only_result(self, tmp_path):
        line = _raw_logs_export_line([_raw_request("s1", {"stringValue": "abc"})])
        _write_stream(tmp_path, [line])
        (tmp_path / "metrics.jsonl").mkdir()

        result = stream_usage.read_report_result(stream_usage.build_reader(tmp_path))

        assert result.state is stream_usage.ReadState.READ
        assert result.report.metrics_state is stream_usage.ReadState.UNOPENABLE
        assert result.report.metrics_check is None

    def test_uninspectable_metrics_make_no_checks_and_no_count_only_result(self, tmp_path):
        sealed = tmp_path / "sealed"
        sealed.mkdir()
        line = _raw_logs_export_line([_raw_request("s1", {"stringValue": "abc"})])
        _write_stream(sealed, [line])

        class SealedMetrics(stream_usage.Files):
            def read_outcome(self, path):
                if path.name == stream_usage.METRICS_FILE:
                    return stream_usage.ReadOutcome(
                        state=stream_usage.ReadState.UNINSPECTABLE, reason="denied"
                    )
                return super().read_outcome(path)

        reader = stream_usage.Reader(files=SealedMetrics(), directory=sealed)
        report = stream_usage.read_report(reader)

        assert report.metrics_state is stream_usage.ReadState.UNINSPECTABLE
        assert report.metrics_check is None
